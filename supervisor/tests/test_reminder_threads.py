"""Scheduler claims, web threads, and inbox delivery for due reminders."""
import multiprocessing
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from supervisor import autonomy, core, messages, order, reminder_threads, reminders, web_alerts, web_chat, webpush

NAME = "example"
NOW = datetime(2026, 12, 4, 9, tzinfo=timezone.utc)
DUE = NOW + timedelta(minutes=1)
TEN_MIN = timedelta(minutes=10)


class ReminderThreadsTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.sup = Path(tmp) / "state"
        agents = Path(tmp) / "agents"
        self.root = agents / NAME
        (self.root / "shaft").mkdir(parents=True)
        (self.root / ".git").touch()
        for module in (core, web_chat, messages):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        for module in (core, messages):
            self.enterContext(mock.patch.object(module, "INSTANCES", agents))
        self.clock = self.enterContext(mock.patch.object(reminders, "_now", return_value=NOW))
        self.enterContext(mock.patch.object(web_chat, "_post", return_value=(404, {"error": {"type": "not_found"}})))
        self.wake = self.enterContext(mock.patch.object(autonomy, "event_wake"))
        self.push = self.enterContext(mock.patch.object(webpush, "notify", return_value=["phone"]))

    def make(self, name=NAME):
        return reminders.create(name, "Check the slides", DUE.isoformat(), by="operator", body="Read the draft.")

    def opened(self):
        row = self.make()
        self.fire_and_pass(DUE)
        return row["id"], reminders.get(row["id"])["thread_id"]

    def fire_and_pass(self, at):
        self.clock.return_value = at
        reminders.fire_due(at)
        reminder_threads.run_pass(at)

    def snooze(self, rid):
        later = DUE + timedelta(hours=1)
        reminders.snooze(rid, by="operator", until=later.isoformat())
        self.fire_and_pass(later)
        return later

    def test_open_for_creates_one_empty_thread_and_later_firing_uses_it(self):
        rid = reminders.create(NAME, "Review the checklist", None, by="operator")["id"]
        row, opened = reminder_threads.open_for(rid)
        self.assertTrue(opened)
        chat, = web_chat.threads(NAME)
        cid = chat["id"]
        self.assertEqual((row["thread_instance"], row["thread_id"]), (NAME, cid))
        self.assertTrue(web_chat.empty(NAME, chat))
        self.assertEqual(list((self.root / "inbox").glob("*")), [])
        self.assertEqual(messages.history(), [])
        self.wake.assert_not_called()
        self.push.assert_not_called()
        self.assertEqual(reminder_threads.open_for(rid), (row, False))
        self.snooze(rid)
        self.assertEqual([m["thread"] for m in messages.history()], [cid])
        self.assertEqual([c["id"] for c in web_chat.threads(NAME)], [cid])

    def test_open_for_replaces_archived_or_missing_chat(self):
        rid = self.make()["id"]
        row, _ = reminder_threads.open_for(rid)
        web_chat.end(row["thread_id"])
        fresh, opened = reminder_threads.open_for(rid)
        self.assertTrue(opened)
        self.assertNotEqual(fresh["thread_id"], row["thread_id"])
        (web_chat._dir() / f"{fresh['thread_id']}.json").unlink()
        replacement, opened = reminder_threads.open_for(rid)
        self.assertTrue(opened)
        self.assertNotEqual(replacement["thread_id"], fresh["thread_id"])

    def test_reopened_thread_is_kept_and_used_for_the_next_firing(self):
        rid, cid = self.opened()
        reminders.finish(rid, "done", by="operator")
        close_at = DUE + timedelta(hours=reminder_threads.KEEP_H)
        reminder_threads.run_pass(close_at)
        web_chat.reopen(NAME, cid)
        self.assertEqual(reminder_threads.thread_id(NAME, rid), cid)
        self.assertEqual(reminder_threads.open_for(rid), (reminders.get(rid), False))
        reminder_threads.run_pass(close_at + reminder_threads.FORGET_AFTER)
        self.assertEqual(reminders.get(rid)["thread_id"], cid)
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        reminders.reopen(rid, by="operator")
        self.snooze(rid)
        self.assertEqual([m["thread"] for m in messages.history()], [cid, cid])

    def test_own_reminder_needs_an_instance_and_concurrent_choices_share_one_thread(self):
        rid = self.make(None)["id"]
        self.assertIsNone(reminders.get(rid)["thread_instance"])
        with self.assertRaises(reminders.Refused):
            reminder_threads.open_for(rid)
        other = "another"
        (self.root.parent / other / "shaft").mkdir(parents=True)
        for choices in ((NAME, NAME), (NAME, other)):
            with self.subTest(choices=choices):
                rid = self.make(None)["id"]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first, second = pool.map(lambda name: reminder_threads.open_for(rid, name), choices)
                self.assertEqual(sorted([first[1], second[1]]), [False, True])
                self.assertEqual(first[0], second[0])
                row = reminders.get(rid)
                self.assertEqual(row, first[0])
                self.assertIsNone(row["instance"])
                self.assertIn(row["thread_instance"], choices)
                self.assertEqual(reminder_threads.thread_id(None, rid), row["thread_id"])
                self.assertFalse(any(r["id"] == rid for r in reminders.listing(row["thread_instance"])))
        self.assertEqual(sum(len(web_chat.threads(name)) for name in (NAME, other)), 2)

    def test_finished_reminder_thread_stays_open_for_keep_hours_after_opening(self):
        rid = self.make()["id"]
        reminders.finish(rid, "done", by="operator")
        keep = timedelta(hours=reminder_threads.KEEP_H)
        opened_at = NOW + keep + TEN_MIN
        self.clock.return_value = opened_at
        row, _ = reminder_threads.open_for(rid)
        cid = row["thread_id"]
        reminder_threads.run_pass(opened_at + keep - timedelta(seconds=1))
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        reminder_threads.run_pass(opened_at + keep)
        self.assertEqual(web_chat.load(cid)["state"], "ended")

    def test_reply_context_uses_current_reminder_only_in_its_thread(self):
        rid = reminders.create(None, "Review the checklist", None, by="operator", body="Read the draft.")["id"]
        row, _ = reminder_threads.open_for(rid, NAME)
        chat = web_chat.load(row["thread_id"])
        reminders.update(rid, by="operator", title="Review the new checklist", due_at=DUE.isoformat())
        reminders.finish(rid, "done", by="operator")
        notes = [m["content"] for m in web_chat._api_messages(chat)
                 if m["role"] == "system" and f"This thread is about the reminder {rid}" in m["content"]]
        note, = notes
        for part in ("«Review the new checklist»", "Read the draft.", "Status: done", DUE.isoformat(),
                     "the operator's own reminder", "Read what the operator writes here in that light"):
            self.assertIn(part, note)
        other = web_chat.new_thread(NAME, "", "Other topic")
        self.assertNotIn(rid, str(web_chat._api_messages(other)))
        with reminders._store(True) as rows:
            del rows[rid]
        self.assertNotIn(rid, str(web_chat._api_messages(chat)))

    def test_reply_context_hides_place_and_observation_when_location_is_off(self):
        place = reminders.place(1, 2, label="Example library")
        rid = reminders.create(NAME, "Pick up the book", None, by="operator", at_place=place)["id"]
        row, _ = reminder_threads.open_for(rid)
        chat = web_chat.load(row["thread_id"])
        self.assertIn("hidden by the location setting", str(web_chat._api_messages(chat)))
        self.assertNotIn("Example library", str(web_chat._api_messages(chat)))
        core.set_location_enabled(NAME, True)
        self.assertIn("arrival at Example library", str(web_chat._api_messages(chat)))
        with reminders._store(True) as rows:
            rows[rid].update(arrived_at=(NOW - TEN_MIN).isoformat(), due_at=NOW.isoformat())
        core.set_location_enabled(NAME, False)
        note = str(web_chat._api_messages(chat))
        self.assertIn("the moment already occurred", note)
        for private in ("Example library", NOW.isoformat(), (NOW - TEN_MIN).isoformat()):
            self.assertNotIn(private, note)

    def test_reply_context_in_a_fired_thread_is_omitted_if_store_is_unreadable(self):
        rid, cid = self.opened()
        chat = web_chat.load(cid)
        context = f"This thread is about the reminder {rid}"
        self.assertIn(context, str(web_chat._api_messages(chat)))
        with mock.patch.object(reminders, "_store", side_effect=RuntimeError("unreadable")), \
                mock.patch.object(web_chat, "log") as log:
            self.assertNotIn(context, str(web_chat._api_messages(chat)))
        self.assertTrue(any("reminder thread context not given" in call.args[0] for call in log.call_args_list))

    def test_undated_reminder_reopens_without_a_date_and_fires_only_once_snoozed(self):
        row = reminders.create(NAME, "Review the checklist", None, by="operator")
        rid = row["id"]
        with mock.patch.object(core, "log") as log:
            self.fire_and_pass(DUE)
        log.assert_not_called()
        self.assertEqual(web_chat.threads(NAME), [])
        self.assertIsNone(reminders.get(rid)["fired_for"])
        self.push.assert_not_called()

        reminders.finish(rid, "done", by="operator")
        reopened = reminders.reopen(rid, by="operator")
        self.assertEqual((reopened["status"], reopened["due_at"], reopened["fire_at"], reopened["due"]),
                         ("open", None, None, False))
        self.assertEqual(reminders.fire_due(DUE + TEN_MIN), 0)

        later = DUE + timedelta(minutes=15)
        snoozed = reminders.snooze(rid, by="operator", preset="15m")
        self.assertEqual((snoozed["status"], snoozed["due_at"], snoozed["snoozed_until"], snoozed["fire_at"]),
                         ("open", later.isoformat(), None, later.isoformat()))
        self.fire_and_pass(later)
        self.assertTrue(reminders.get(rid)["due"])
        chat, = web_chat.threads(NAME)
        self.assertEqual(chat["id"], reminders.get(rid)["thread_id"])
        reminder_threads.run_pass(later + TEN_MIN)
        self.push.assert_called_once()

    def test_due_reminder_opens_one_thread_and_tells_the_instance_there(self):
        row = self.make()
        self.assertIsNone(row["thread_id"])
        self.fire_and_pass(DUE)
        chat, = web_chat.threads(NAME)
        cid = chat["id"]
        self.assertEqual(chat["title"], "⏰ Check the slides")
        note, = messages.history()
        self.assertEqual((note["thread"], note["settled"]), (cid, True))
        self.assertEqual(note["shown"], f"⏰ Check the slides · due {DUE.astimezone():%H:%M} — {NAME} looks at it here")
        self.assertIn("Read the draft.", note["text"])
        self.assertIn(f"read_thread(id='{cid}')", note["text"])
        self.assertIn(f"send_message(to='operator', conversation='{cid}')", note["text"])
        self.assertIn(f"SHAFT notified the operator's devices at {DUE.astimezone():%H:%M}.", note["text"])
        self.assertIn("Never merely repeat the reminder.", note["text"])
        self.wake.assert_called_once_with(NAME, "message from the operator")
        with reminders._store() as rows:
            self.assertEqual(rows[row["id"]]["told_for"], DUE.isoformat())
            self.assertEqual(rows[row["id"]]["delivered_for"], DUE.isoformat())
        self.assertEqual(reminders.get(row["id"])["thread_id"], cid)
        self.push.assert_called_once()

        reminder_threads.run_pass(DUE)
        self.assertEqual(web_chat.threads(NAME), [chat])
        self.assertEqual(messages.history(), [note])
        self.push.assert_called_once()

    def reply(self, cid, at):
        messages.record(self.sup, self.sup / "reply.md", NAME, "operator", "note", at, "The slides are ready.",
                        alert=("web", "test"), thread=cid)

    def test_thread_reply_does_not_push_the_reminder_again(self):
        rid, cid = self.opened()
        self.reply(cid, DUE + TEN_MIN / 2)
        reply = next(m for m in messages.history() if m["from"] == NAME)
        self.assertEqual(web_alerts.event(reply)["url"], f"/i/{NAME}/chat?id={cid}")
        self.fire_and_pass(DUE + TEN_MIN)
        self.fire_and_pass(DUE + TEN_MIN + timedelta(minutes=1))
        self.push.assert_called_once()
        with reminders._store() as rows:
            self.assertEqual(rows[rid]["pushed_for"], DUE.isoformat())

    def test_regression_423_pushes_at_due_time_even_when_instance_never_replies(self):
        row = self.make()
        self.fire_and_pass(DUE - timedelta(seconds=1))
        self.push.assert_not_called()
        self.clock.return_value = DUE
        reminders.fire_due()
        self.push.assert_called_once_with({"title": f"{NAME}: Check the slides", "body": "Read the draft.",
                                           "url": f"/reminders?reminder={row['id']}", "tag": "reminder-" + row["id"],
                                           "reminder_at": DUE.isoformat()})
        self.assertEqual(reminders.get(row["id"])["status"], "open")
        self.assertEqual(messages.history(), [])
        for seconds in (0, 1, 30, 600, 660):
            self.fire_and_pass(DUE + timedelta(seconds=seconds))
        self.push.assert_called_once()
        self.assertEqual(len(messages.history()), 1)

    def test_old_mid_grace_firing_is_pushed_on_first_tick(self):
        rid = self.make()["id"]
        reminders._claim_due(DUE)
        reminder_threads.run_pass(DUE)
        self.fire_and_pass(DUE + timedelta(seconds=30))
        self.push.assert_called_once()
        with reminders._store() as rows:
            self.assertEqual(rows[rid]["pushed_for"], DUE.isoformat())

    def test_old_firing_never_attempted_is_pushed_even_after_an_hour(self):
        rid = self.make()["id"]
        reminders._claim_due(DUE)
        self.fire_and_pass(DUE + timedelta(hours=2))
        self.push.assert_called_once()
        with reminders._store() as rows:
            self.assertEqual(rows[rid]["pushed_for"], DUE.isoformat())

    def test_previous_firings_reply_does_not_cover_a_snooze(self):
        rid, cid = self.opened()
        self.reply(cid, DUE + TEN_MIN / 2)
        later = self.snooze(rid)
        self.fire_and_pass(later + TEN_MIN)
        self.assertEqual(self.push.call_count, 2)
        self.assertEqual(self.push.call_args.args[0]["reminder_at"], later.isoformat())

    def test_snooze_or_cancel_between_claim_and_push_skips_the_old_firing(self):
        for action in ("snooze", "cancel"):
            with self.subTest(action=action):
                self.clock.return_value = NOW
                rid = self.make()["id"]
                self.clock.return_value = DUE
                row, = reminders._claim_due(DUE)
                if action == "snooze":
                    reminders.snooze(rid, by="operator", preset="1h")
                else:
                    reminders.finish(rid, "cancelled", by="operator")
                reminders._notify_firing(row)
        self.push.assert_not_called()

    def test_regression_missing_pushed_for_does_not_push_existing_firing_on_deploy(self):
        rid = self.make()["id"]
        reminders._claim_due(DUE)
        with reminders._store(True) as rows:
            del rows[rid]["pushed_for"]
        self.fire_and_pass(DUE + TEN_MIN)
        self.push.assert_not_called()
        later = self.snooze(rid)
        self.fire_and_pass(later + TEN_MIN)
        self.push.assert_called_once()

    def test_no_devices_is_recorded_and_the_note_asks_the_instance_to_message(self):
        self.push.return_value = []
        rid, _ = self.opened()
        note, = messages.history()
        self.assertIn("SHAFT could not notify any of the operator's devices.", note["text"])
        self.assertIn("Unless his devices were notified, always send it, even if you have nothing to add.", note["text"])
        with reminders._store() as rows:
            self.assertEqual(rows[rid]["pushed_for"], DUE.isoformat())
            self.assertIsNone(rows[rid]["pushed_at"])
        self.fire_and_pass(DUE + TEN_MIN)
        self.push.assert_called_once()

    def test_thread_note_reads_push_result_after_web_claim(self):
        row = self.make()
        self.clock.return_value = DUE
        reminders._claim_due(DUE)
        claimed, = reminders.claim_untold(DUE)
        self.assertIsNone(claimed["pushed_for"])
        reminders.fire_due()
        reminder_threads._deliver(claimed, DUE)
        note, = messages.history()
        self.assertIn(f"SHAFT notified the operator's devices at {DUE.astimezone():%H:%M}.", note["text"])
        self.assertIn(row["id"], note["text"])

    def test_crash_after_queuing_retries_after_the_lease(self):
        self.make()
        self.clock.return_value = DUE
        self.push.side_effect = SystemExit(1)
        with self.assertRaises(SystemExit):
            reminders.fire_due()
        self.push.side_effect = None
        self.fire_and_pass(DUE + reminders.PUSH_LEASE - timedelta(seconds=1))
        self.push.assert_called_once()
        self.fire_and_pass(DUE + reminders.PUSH_LEASE)
        self.fire_and_pass(DUE + TEN_MIN)
        self.assertEqual(self.push.call_count, 2)
        self.assertEqual(self.push.call_args_list[0], self.push.call_args_list[1])

    def test_notification_failures_retry_until_one_hour_after_firing(self):
        self.push.side_effect = OSError("queue failed")
        self.opened()
        note, = messages.history()
        self.assertIn("SHAFT has not managed to notify", note["text"])
        self.fire_and_pass(DUE + reminders.PUSH_LEASE)
        self.assertEqual(self.push.call_count, 2)
        self.fire_and_pass(DUE + reminders.PUSH_RETRY - timedelta(seconds=1))
        self.assertEqual(self.push.call_count, 3)
        self.fire_and_pass(DUE + reminders.PUSH_RETRY + reminders.PUSH_LEASE)
        self.assertEqual(self.push.call_count, 3)

    def test_concurrent_scheduler_and_web_claim_only_one_push(self):
        row = self.make()
        self.clock.return_value = DUE
        ctx = multiprocessing.get_context("fork")
        entered, release = ctx.Event(), ctx.Event()

        def notify(event):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("push timed out in test")
            return ["phone"]

        self.push.side_effect = notify
        worker = ctx.Process(target=reminders.fire_due)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.push.side_effect = AssertionError("second process tried to push")
            self.assertEqual(reminders.fire_due(), 0)
            self.push.assert_not_called()
        finally:
            release.set()
            worker.join(3)
            if worker.is_alive():
                worker.terminate()
                worker.join()
        self.assertEqual(worker.exitcode, 0)
        with reminders._store() as rows:
            self.assertEqual(rows[row["id"]]["pushed_for"], DUE.isoformat())
        reminders.fire_due()
        self.push.assert_not_called()

    def test_snooze_and_refire_tells_in_the_same_thread(self):
        rid, cid = self.opened()
        self.clock.return_value = DUE + timedelta(minutes=5)
        later = DUE + timedelta(hours=1)
        reminders.snooze(rid, by="operator", until=later.isoformat())
        self.fire_and_pass(DUE + timedelta(minutes=10))
        self.push.assert_called_once()
        self.fire_and_pass(later)
        self.assertEqual([m["thread"] for m in messages.history()], [cid, cid])
        entry = reminder_threads._read(reminder_threads._path(NAME))["reminders"][rid]
        self.assertEqual(entry["fired"], [DUE.isoformat(), later.isoformat()])

    def test_reopen_and_edit_due_time_each_deliver_a_new_firing(self):
        rid, cid = self.opened()
        reminders.finish(rid, "done", by="operator")
        reminders.reopen(rid, by="operator")
        self.fire_and_pass(DUE)
        later = DUE + timedelta(hours=1)
        reminders.update(rid, by="operator", due_at=later.isoformat())
        self.fire_and_pass(later)
        self.assertEqual([m["thread"] for m in messages.history()], [cid, cid, cid])

    def test_operator_ended_thread_is_replaced_on_refire(self):
        rid, cid = self.opened()
        web_chat.end(cid)
        self.assertIsNone(reminders.get(rid)["thread_id"])
        self.snooze(rid)
        fresh, = web_chat.threads(NAME)
        self.assertNotEqual(fresh["id"], cid)
        self.assertEqual(reminders.get(rid)["thread_id"], fresh["id"])
        self.assertEqual([m["thread"] for m in messages.history()], [cid, fresh["id"]])

    def test_paused_instance_still_gets_an_unread_note(self):
        core.set_paused(NAME, True, note=False)
        with mock.patch.object(autonomy, "event_wake", wraps=autonomy.event_wake):
            _, cid = self.opened()
        note, = messages.history()
        self.assertEqual((note["thread"], note["read"]), (cid, False))

    def test_operator_reminder_without_instance_opens_no_thread(self):
        row = self.make(None)
        self.fire_and_pass(DUE)
        self.assertIsNone(reminders.get(row["id"])["thread_id"])
        self.assertEqual(web_chat.threads(NAME), [])
        self.assertEqual(messages.history(), [])
        self.push.assert_called_once()
        self.assertEqual(reminders.reminder_of(self.push.call_args.args[0]), row["id"])

    def test_done_before_the_web_pass_skips_delivery(self):
        row = self.make()
        reminders.fire_due(DUE)
        reminders.finish(row["id"], "done", by="operator")
        reminder_threads.run_pass(DUE)
        self.assertEqual(web_chat.threads(NAME), [])
        self.assertEqual(messages.history(), [])

    def test_snooze_after_web_claim_skips_delivery_until_the_new_firing(self):
        rid = self.make()["id"]
        reminders.fire_due(DUE)
        deliver = reminder_threads._deliver
        later = DUE + timedelta(hours=1)

        def snooze_then_deliver(row, now):
            reminders.snooze(rid, by="operator", until=later.isoformat())
            deliver(row, now)

        with mock.patch.object(reminder_threads, "_deliver", side_effect=snooze_then_deliver):
            reminder_threads.run_pass(DUE)
        self.fire_and_pass(DUE + timedelta(minutes=11))
        self.assertEqual(web_chat.threads(NAME), [])
        self.assertEqual(messages.history(), [])
        self.push.assert_called_once()
        self.fire_and_pass(later)
        self.assertEqual(self.push.call_count, 2)
        chat, = web_chat.threads(NAME)
        note, = messages.history()
        self.assertEqual(note["thread"], chat["id"])

    def test_regression_double_tell_race_scheduler_fallback_claim_preempts_web_delivery(self):
        row = self.make()
        fired = DUE + timedelta(hours=1)
        reminders.fire_due(fired)
        reminders.fire_due(fired + timedelta(minutes=9, seconds=59))
        self.assertEqual(messages.history(), [])
        self.push.assert_called_once()
        self.fire_and_pass(fired + timedelta(minutes=10))
        self.fire_and_pass(fired + timedelta(minutes=11))
        note, = messages.history()
        self.assertEqual(note["from"], "supervisor (reminders)")
        with reminders._store() as rows:
            self.assertEqual(note["text"], reminders._instance_note(rows[row["id"]]))
        self.assertEqual(web_chat.threads(NAME), [])
        self.wake.assert_called_once_with(NAME, f"reminder {row['id']} due")
        self.push.assert_called_once()
        self.assertEqual(self.push.call_args.args[0]["reminder_at"], DUE.isoformat())

    def test_scheduler_recovers_a_web_claim_that_never_delivered(self):
        rid = self.make()["id"]
        reminders.fire_due(DUE)
        claimed_at = DUE + timedelta(minutes=2)
        with mock.patch.object(reminder_threads, "_deliver") as deliver:
            reminder_threads.run_pass(claimed_at)
        claimed, _ = deliver.call_args.args
        reminders.fire_due(DUE + timedelta(minutes=11))
        self.assertEqual(messages.history(), [])
        self.push.assert_called_once()
        fallback_at = claimed_at + timedelta(minutes=10, seconds=1)
        reminders.fire_due(fallback_at)
        note, = messages.history()
        self.assertEqual(note["from"], "supervisor (reminders)")
        self.assertIn(f"{rid} is due now: Check the slides", note["text"])
        reminders.fire_due(fallback_at + timedelta(minutes=1))
        reminder_threads._deliver(claimed, fallback_at)
        self.assertEqual(messages.history(), [note])
        self.assertEqual(web_chat.threads(NAME), [])
        self.push.assert_called_once()
        self.assertEqual(self.push.call_args.args[0]["reminder_at"], DUE.isoformat())

    def test_legacy_web_claim_without_delivered_for_counts_as_handled(self):
        rid, cid = self.opened()
        with reminders._store(True) as rows:
            rows[rid].pop("delivered_for", None)
        self.fire_and_pass(DUE + timedelta(minutes=11))
        note, = messages.history()
        self.assertEqual(note["thread"], cid)

    def test_loop_runs_another_pass_after_pass_and_logging_failures(self):
        with mock.patch.object(reminder_threads.threading, "Thread") as thread:
            stop = reminder_threads.start()
        loop = thread.call_args.kwargs["target"]
        failures = iter((OSError("pass failed"), SystemExit(1)))

        def pass_once():
            if (failure := next(failures, None)) is not None:
                raise failure
            stop.set()

        with mock.patch.object(reminder_threads, "EVERY_S", 0), \
                mock.patch.object(core, "log", side_effect=OSError("log failed")), \
                mock.patch.object(reminder_threads, "run_pass", side_effect=pass_once) as run_pass:
            loop()
        self.assertTrue(stop.is_set())
        self.assertEqual(run_pass.call_count, 3)

    def test_loop_shortens_wait_for_next_unfired_reminder(self):
        self.make()
        self.clock.return_value = DUE - timedelta(seconds=2)
        with reminders._store(True) as rows:
            rows["bad"] = {"status": "open", "due_at": "bad time"}
        with mock.patch.object(reminder_threads.threading, "Thread") as thread:
            stop = reminder_threads.start()
        with mock.patch.object(stop, "wait", side_effect=lambda _: stop.set()) as wait:
            thread.call_args.kwargs["target"]()
        wait.assert_called_once_with(2)

    def test_live_conversation_lists_five_recent_active_firings_newest_first(self):
        chat = web_chat.new_thread(NAME, "", "Live chat")
        self.assertEqual(web_chat._reminder_note(chat), "")
        ids = []
        for i in range(9):
            at = DUE + timedelta(minutes=i)
            self.clock.return_value = at - timedelta(minutes=1)
            row = reminders.create(NAME, f"Reminder {i}", at.isoformat(), by=NAME)
            self.clock.return_value = at
            reminders.fire_due()
            ids.append(row["id"])
        other = reminders.create("other", "Other instance", (at + timedelta(seconds=1)).isoformat(), by="other")
        self.clock.return_value += timedelta(seconds=1)
        reminders.fire_due()
        with reminders._store(True) as rows:
            rows[ids[-1]]["title"] = "One\nline"
            rows[ids[-2]]["pushed_at"] = None
            rows[ids[-3]]["pushed_for"] = None
            rows[ids[0]]["fired_at"] = (DUE - timedelta(hours=13)).isoformat()
        reminders.finish(ids[1], "cancelled", by="operator")
        block = web_chat._reminder_note(chat)
        self.assertEqual(len(block.splitlines()), 6)
        self.assertIn("One line", block)
        self.assertNotIn(other["id"], block)
        self.assertIn("SHAFT could not notify any", block)
        self.assertIn("SHAFT has not managed to notify", block)
        self.assertIn(f"fired {at.astimezone():%H:%M}", block)
        self.assertEqual([line.split("(")[1].split(",")[0] for line in block.splitlines()[1:]], ids[-1:-6:-1])
        self.assertIn({"role": "system", "content": block}, web_chat._api_messages(chat))
        self.clock.return_value += timedelta(seconds=1)
        self.assertEqual(web_chat._reminder_note(chat), block)
        self.clock.return_value += timedelta(hours=12)
        self.assertEqual(web_chat._reminder_note(chat), "")
        self.clock.return_value -= timedelta(hours=12)
        for rid in ids[2:]:
            reminders.finish(rid, "done", by="operator")
        self.assertEqual(web_chat._reminder_note(chat), "")

    def test_regression_fired_legacy_row_without_told_for_is_not_delivered_on_deploy(self):
        row = self.make()
        reminders.fire_due(DUE)
        with reminders._store(True) as rows:
            del rows[row["id"]]["told_for"]
        self.fire_and_pass(DUE + timedelta(minutes=20))
        self.assertEqual(web_chat.threads(NAME), [])
        self.assertEqual(messages.history(), [])
        self.snooze(row["id"])
        note, = messages.history()
        self.assertEqual(note["thread"], reminders.get(row["id"])["thread_id"])

    def test_open_or_delivery_failure_falls_back_to_inbox(self):
        for target, attr in ((web_chat, "new_thread"), (messages, "deliver_background")):
            with self.subTest(step=attr):
                row = self.make()
                with mock.patch.object(target, attr, side_effect=OSError("test failure")):
                    self.fire_and_pass(DUE)
                self.clock.return_value = NOW
                notes = [m for m in messages.history() if row["id"] in m["text"]]
                self.assertEqual([m["from"] for m in notes], ["supervisor (reminders)"])
                self.assertEqual(reminders.reminder_of(self.push.call_args.args[0]), row["id"])

    def test_tidy_closes_untouched_thread_at_keep_hours_and_forgets_it_after_30_days(self):
        rid, cid = self.opened()
        reminders.finish(rid, "done", by="operator")
        close_at = DUE + timedelta(hours=reminder_threads.KEEP_H)
        reminder_threads.run_pass(close_at - timedelta(seconds=1))
        self.assertEqual(reminders.get(rid)["thread_id"], cid)
        reminder_threads.run_pass(close_at)
        self.assertEqual(web_chat.load(cid)["state"], "ended")
        self.assertIsNone(reminders.get(rid)["thread_id"])
        reminder_threads.run_pass(close_at + timedelta(days=30))
        self.assertEqual(reminder_threads._read(reminder_threads._path(NAME)), {"reminders": {}})

    def test_tidy_waits_keep_hours_after_it_first_finds_the_reminder_missing(self):
        rid, cid = self.opened()
        with reminders._store(True) as rows:
            del rows[rid]
        missing_at = DUE + timedelta(days=2)
        reminder_threads.run_pass(missing_at)
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        reminder_threads.run_pass(missing_at + timedelta(hours=reminder_threads.KEEP_H))
        self.assertEqual(web_chat.load(cid)["state"], "ended")

    def test_tidy_keeps_threads_with_operator_turns_notes_or_pins(self):
        for safeguard in ("turn", "note", "pin"):
            with self.subTest(safeguard=safeguard):
                self.clock.return_value = NOW
                rid, cid = self.opened()
                if safeguard == "turn":
                    chat = web_chat.load(cid)
                    chat["turns"] = [{"role": "user", "content": "My notes", "ts": DUE.isoformat()}]
                    web_chat.save(chat)
                elif safeguard == "note":
                    messages.deliver_background(NAME, "My notes", shown="My notes", thread=(cid, "Check the slides"))
                else:
                    order.set_thread_pin(NAME, cid, True)
                reminders.finish(rid, "done", by="operator")
        reminder_threads.run_pass(DUE + timedelta(hours=reminder_threads.KEEP_H + 1))
        self.assertEqual(len(web_chat.threads(NAME)), 3)

    def _open_at(self, at):
        self.clock.return_value = at - timedelta(minutes=1)
        local = at.astimezone().replace(tzinfo=None)
        with mock.patch.object(web_chat, "_now", return_value=local.isoformat(timespec="seconds")), \
                mock.patch.object(messages, "datetime", wraps=datetime) as msg_clock:
            msg_clock.now.return_value = local
            row = reminders.create(NAME, "Check the slides", at.isoformat(), by="operator", body="Read the draft.")
            self.fire_and_pass(at)
            return row["id"], reminders.get(row["id"])["thread_id"]

    def test_thread_ids_returns_open_and_closed_and_caches_unchanged_file(self):
        self.assertEqual(reminder_threads.thread_ids(NAME), set())
        self.assertEqual(reminder_threads.thread_ids("../bad"), set())
        rid1, cid1 = self.opened()
        self.clock.return_value = NOW
        rid2, cid2 = self.opened()
        reminders.finish(rid1, "done", by="operator")
        reminder_threads.run_pass(DUE + timedelta(hours=reminder_threads.KEEP_H))
        self.assertEqual(web_chat.load(cid1)["state"], "ended")
        self.assertEqual(web_chat.load(cid2)["state"], "idle")
        self.assertEqual(reminder_threads.thread_ids(NAME), {cid1, cid2})
        with mock.patch.object(reminder_threads, "_read", side_effect=AssertionError("should not reparse unchanged file")):
            self.assertEqual(reminder_threads.thread_ids(NAME), {cid1, cid2})
        self.clock.return_value = NOW
        _, cid3 = self.opened()
        self.assertEqual(reminder_threads.thread_ids(NAME), {cid1, cid2, cid3})

    def test_tidy_closes_touched_reminder_thread_after_quiet_keep_hours_and_not_before(self):
        keep = timedelta(hours=reminder_threads.KEEP_H)

        # Turn written after finish: must wait KEEP_H after last activity, not just finished + KEEP_H.
        rid, cid = self._open_at(DUE)
        self.clock.return_value = DUE
        reminders.finish(rid, "done", by="operator")
        turn_at = DUE + timedelta(hours=4)
        chat = web_chat.load(cid)
        chat["turns"] = [{"role": "user", "content": "Follow up",
                          "ts": turn_at.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")}]
        web_chat.save(chat)
        reminder_threads.run_pass(DUE + keep)
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        reminder_threads.run_pass(turn_at + keep - timedelta(seconds=1))
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        reminder_threads.run_pass(turn_at + keep)
        self.assertEqual(web_chat.load(cid)["state"], "ended")

        # Turn written before finish: must wait finished + KEEP_H as well as quiet KEEP_H.
        rid2, cid2 = self._open_at(DUE)
        chat2 = web_chat.load(cid2)
        chat2["turns"] = [{"role": "user", "content": "Early note",
                           "ts": DUE.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")}]
        web_chat.save(chat2)
        finish_at = DUE + timedelta(hours=5)
        self.clock.return_value = finish_at
        reminders.finish(rid2, "done", by="operator")
        reminder_threads.run_pass(DUE + keep)
        self.assertEqual(web_chat.load(cid2)["state"], "idle")
        reminder_threads.run_pass(finish_at + keep - timedelta(seconds=1))
        self.assertEqual(web_chat.load(cid2)["state"], "idle")
        reminder_threads.run_pass(finish_at + keep)
        self.assertEqual(web_chat.load(cid2)["state"], "ended")

        # Operator unsettled background note (no turns): also closes after quiet KEEP_H.
        rid3, cid3 = self._open_at(DUE)
        note_at = DUE + timedelta(hours=2)
        note_local = note_at.astimezone().replace(tzinfo=None)
        with mock.patch.object(messages, "datetime", wraps=datetime) as msg_clock:
            msg_clock.now.return_value = note_local
            messages.deliver_background(NAME, "My note", shown="My note", thread=(cid3, "Check the slides"))
        self.clock.return_value = DUE
        reminders.finish(rid3, "done", by="operator")
        reminder_threads.run_pass(note_at + keep - timedelta(seconds=1))
        self.assertEqual(web_chat.load(cid3)["state"], "idle")
        reminder_threads.run_pass(note_at + keep)
        self.assertEqual(web_chat.load(cid3)["state"], "ended")

    def test_tidy_never_closes_pinned_replying_or_queued_touched_reminder_threads(self):
        cids = []
        for guard in ("pin", "replying", "queued"):
            rid, cid = self._open_at(DUE)
            chat = web_chat.load(cid)
            chat["turns"] = [{"role": "user", "content": "Notes",
                              "ts": DUE.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")}]
            if guard == "replying":
                chat["state"] = "replying"
            elif guard == "queued":
                chat["queued"] = [{"role": "user", "content": "Still waiting"}]
            web_chat.save(chat)
            if guard == "pin":
                order.set_thread_pin(NAME, cid, True)
            self.clock.return_value = DUE
            reminders.finish(rid, "done", by="operator")
            cids.append((guard, cid))
        reminder_threads.run_pass(DUE + timedelta(days=5))
        for guard, cid in cids:
            with self.subTest(guard=guard):
                self.assertNotEqual(web_chat.load(cid)["state"], "ended")

"""Event threads: relevant calendar events open as threads the instance prepares, follow the event, sort after the
pins by start, close when untouched after the event, and receive the meeting's outcome request."""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from supervisor import app_api, broker, calendar as gcal, core, event_threads as et, messages, metrics, order, pushes
from supervisor import web, web_alerts, web_chat, web_seen
from supervisor.tests.test_background_messages import Fixture

ME = "me@example.com"
NOW = datetime(2026, 12, 4, 9, 0).astimezone()
GRANT = {"account": "work", "calendar": "primary", "name": "Work"}


def event(eid="e1", start=NOW + timedelta(hours=3), minutes=60, **extra):
    ev = {"id": eid, "iCalUID": f"{eid}@google.com", "summary": f"Review {eid}", "status": "confirmed",
          "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(minutes=minutes)).isoformat()},
          "organizer": {"email": "ann@example.com"},
          "attendees": [{"email": ME, "self": True, "responseStatus": "accepted"},
                        {"email": "ann@example.com", "displayName": "Ann", "responseStatus": "accepted"}]}
    ev.update(extra)
    return ev


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sup = Path(tmp.name)
        for target in (core, web_chat):
            p = mock.patch.object(target, "SUP_DIR", self.sup)
            p.start()
            self.addCleanup(p.stop)
        et._cache.clear()
        self.told = []
        p = mock.patch.object(messages, "deliver_event_preparation",
                              side_effect=lambda name, text, **kw: self.told.append((name, text, kw)))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(messages, "history", return_value=[])   # no message log but the test's own
        p.start()
        self.addCleanup(p.stop)
        self.listed: list[dict] = []
        self.read = {"work/primary"}
        p = mock.patch.object(et, "_listing", side_effect=lambda name, now: (
            {et.key(ev): (GRANT, ME, ev) for ev in self.listed}, set(self.read)))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(web_chat, "_post", return_value=(404, {"error": {"type": "not_found"}}))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(core, "calendar_grants", return_value=[GRANT])
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(core, "secrets_env", return_value={})
        p.start()
        self.addCleanup(p.stop)

    def sync(self, now=NOW):
        et.sync("wisp", now)
        return et._read(et._path("wisp"))["events"]


class RelevanceTest(unittest.TestCase):
    def test_a_meeting_with_someone_else_is_relevant(self):
        self.assertTrue(et.relevant(event(), ME))

    def test_what_is_not_a_meeting_with_others_is_left_out(self):
        alone = event(attendees=[{"email": ME, "self": True}])
        room = event(attendees=[{"email": ME, "self": True}, {"email": "r@resource.calendar.google.com", "resource": True}])
        no_list = event()
        no_list.pop("attendees")
        declined = event(attendees=[{"email": ME, "self": True, "responseStatus": "declined"}, {"email": "a@x.com"}])
        all_day = event()
        all_day.update(start={"date": "2026-12-05"}, end={"date": "2026-12-06"})
        for name, ev in [("alone", alone), ("room only", room), ("no attendees", no_list), ("declined", declined),
                         ("all day", all_day), ("focus", event(eventType="focusTime")),
                         ("out of office", event(eventType="outOfOffice")), ("cancelled", event(status="cancelled"))]:
            with self.subTest(name):
                self.assertFalse(et.relevant(ev, ME))

    def test_the_account_address_counts_as_the_operator_without_the_self_flag(self):
        ev = event(attendees=[{"email": ME.upper()}, {"email": "ann@example.com"}])
        self.assertEqual([a["email"] for a in et.others(ev, ME)], ["ann@example.com"])

    def test_one_event_on_two_calendars_is_one_key_and_a_moved_occurrence_keeps_its_key(self):
        a, b = event(), event()
        b["id"] = "other-copy-id"
        self.assertEqual(et.key(a), et.key(b))
        occ = event(eid="s_20261204T120000Z", recurringEventId="s", iCalUID="s@google.com",
                    originalStartTime={"dateTime": "2026-12-04T12:00:00Z"})
        moved = {**occ, "start": {"dateTime": (NOW + timedelta(hours=6)).isoformat()}}
        self.assertEqual(et.key(occ), et.key(moved))
        nxt = {**occ, "originalStartTime": {"dateTime": "2026-12-11T12:00:00Z"}}
        self.assertNotEqual(et.key(occ), et.key(nxt))


class SyncTest(Base):
    def test_a_relevant_event_opens_one_thread_and_asks_the_instance_there(self):
        self.listed = [event()]
        events = self.sync()
        (entry,) = events.values()
        chat = web_chat.load(entry["cid"])
        self.assertEqual((chat["instance"], chat["title"], chat["state"]), ("wisp", "Review e1", "idle"))
        (name, text, kw) = self.told[0]
        self.assertEqual((name, kw["thread"], kw["start"]), ("wisp", (entry["cid"], "Review e1"), entry["start"]))
        self.assertIn(f"conversation='{entry['cid']}'", text)
        self.assertIn(gcal.handle("work", "primary", "e1"), text)
        self.assertIn("If it needs no preparation, say so in one line.", text)
        self.assertNotIn("hidden", entry)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], [entry["cid"]])
        self.assertEqual(entry["people"], ["Ann"])
        self.sync()                                     # a second pass opens nothing more
        self.assertEqual(len(web_chat.chats("wisp")), 1)
        self.assertEqual(len(self.told), 1)

    def test_no_thread_for_an_event_already_over_or_irrelevant(self):
        self.listed = [event(eid="past", start=NOW - timedelta(hours=3)), event(eid="solo", attendees=[])]
        self.assertEqual(self.sync(), {})
        self.assertEqual(web_chat.chats("wisp"), [])

    def test_a_moved_event_updates_its_row_and_tells_the_instance(self):
        self.listed = [event()]
        self.sync()
        later = NOW + timedelta(hours=5)
        self.listed = [event(start=later)]
        (entry,) = self.sync().values()
        self.assertEqual(entry["start"], later.isoformat(timespec="seconds"))
        self.assertIn("Event moved", self.told[-1][1])
        self.assertEqual(et.index("wisp")[entry["cid"]]["start"], entry["start"])

    def test_a_declined_event_is_marked_cancelled_then_back_on_when_accepted_again(self):
        self.listed = [event()]
        self.sync()
        declined = event(attendees=[{"email": ME, "self": True, "responseStatus": "declined"},
                                    {"email": "ann@example.com"}])
        self.listed = [declined]
        (entry,) = self.sync().values()
        self.assertTrue(entry["cancelled"])
        self.assertIn("cancelled or declined", self.told[-1][1])
        self.assertFalse(et.upcoming(et.index("wisp")[entry["cid"]], NOW))
        self.sync()                                     # said once
        self.assertEqual(len(self.told), 2)
        self.listed = [event()]
        (entry,) = self.sync().values()
        self.assertFalse(entry["cancelled"])
        self.assertIn("back on", self.told[-1][1])

    def test_an_event_gone_from_the_listing_is_checked_and_marked_cancelled(self):
        self.listed = [event()]
        self.sync()
        self.listed = []
        with mock.patch("supervisor.google.Account") as acct, \
                mock.patch.object(gcal, "event", side_effect=gcal.NotVisible("gone")):
            acct.return_value.require.return_value.address = ME
            (entry,) = self.sync().values()
        self.assertTrue(entry["cancelled"])

    def test_a_calendar_that_could_not_be_read_marks_nothing_gone(self):
        self.listed = [event()]
        self.sync()
        self.listed, self.read = [], set()
        with mock.patch.object(gcal, "event") as fetched:
            (entry,) = self.sync().values()
        fetched.assert_not_called()
        self.assertFalse(entry["cancelled"])


class TidyTest(Base):
    def open_one(self):
        self.listed = [event()]
        (entry,) = self.sync().values()
        return entry

    def test_an_untouched_thread_closes_keep_hours_after_its_event(self):
        entry = self.open_one()
        end = datetime.fromisoformat(entry["end"])
        self.sync(end + timedelta(hours=et.KEEP_H) - timedelta(minutes=1))
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        (entry,) = self.sync(end + timedelta(hours=et.KEEP_H, minutes=1)).values()
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")
        self.assertTrue(entry["closed"])
        self.assertEqual(et.index("wisp"), {})

    def test_a_thread_the_operator_wrote_in_or_pinned_stays(self):
        entry = self.open_one()
        chat = web_chat.load(entry["cid"])
        chat["turns"] = [{"role": "user", "content": "notes", "ts": "2026-12-04T10:00:00"}]
        web_chat.save(chat)
        late = datetime.fromisoformat(entry["end"]) + timedelta(days=2)
        self.sync(late)
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        chat["turns"] = []
        web_chat.save(chat)
        order.set_thread_pin("wisp", entry["cid"], True)
        self.sync(late)
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")

    def test_a_next_cycle_note_of_the_operator_keeps_it_but_the_supervisors_own_do_not(self):
        entry = self.open_one()
        late = datetime.fromisoformat(entry["end"]) + timedelta(days=2)
        own = {"from": "operator", "to": "wisp", "thread": entry["cid"], "settled": True, "ts": "x", "text": "t"}
        mine = {**own, "settled": False}
        with mock.patch.object(messages, "history", return_value=[own, mine]):
            self.sync(late)
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        with mock.patch.object(messages, "history", return_value=[own]):
            self.sync(late)
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")

    def test_a_thread_the_operator_closed_is_never_opened_again(self):
        entry = self.open_one()
        web_chat.end(entry["cid"])
        events = self.sync()
        self.assertTrue(events[et.key(event())]["closed"])
        self.assertEqual(len(web_chat.chats("wisp")), 1)

    def test_thread_ids_returns_open_and_closed_and_caches_unchanged_file(self):
        self.assertEqual(et.thread_ids("wisp"), set())
        self.assertEqual(et.thread_ids("../bad"), set())
        ev1 = event(eid="e1", start=NOW + timedelta(hours=1))
        ev2 = event(eid="e2", start=NOW + timedelta(hours=20))
        self.listed = [ev1, ev2]
        events = self.sync()
        cid1, cid2 = events[et.key(ev1)]["cid"], events[et.key(ev2)]["cid"]
        end1 = datetime.fromisoformat(events[et.key(ev1)]["end"])
        self.sync(end1 + timedelta(hours=et.KEEP_H, minutes=1))
        self.assertEqual(set(et.index("wisp")), {cid2})
        self.assertEqual(et.thread_ids("wisp"), {cid1, cid2})
        with mock.patch.object(et, "_read", side_effect=AssertionError("should not reparse unchanged file")):
            self.assertEqual(et.thread_ids("wisp"), {cid1, cid2})

    def test_touched_meeting_thread_closes_after_archive_days_quiet_not_at_six_nor_when_pinned(self):
        self.assertEqual(et.ARCHIVE_DAYS, 7)
        now_local = NOW.replace(tzinfo=None).isoformat(timespec="seconds")
        with mock.patch.object(web_chat, "_now", return_value=now_local):
            entry = self.open_one()
        end = datetime.fromisoformat(entry["end"])
        turn_at = end + timedelta(hours=1)
        chat = web_chat.load(entry["cid"])
        chat["turns"] = [{"role": "user", "content": "Action items",
                          "ts": turn_at.replace(tzinfo=None).isoformat(timespec="seconds")}]
        web_chat.save(chat)
        self.sync(turn_at + timedelta(days=6))
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        self.sync(turn_at + timedelta(days=7) - timedelta(seconds=1))
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        (updated_entry,) = self.sync(turn_at + timedelta(days=7)).values()
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")
        self.assertTrue(updated_entry["closed"])

    def test_meeting_close_holds_the_instance_lock_from_pin_check_to_end(self):
        """Review 2026-12-15: _tidy read the pins, then ended the thread without the instance lock, so a pin set in
        between (set_thread_pin takes that lock) was ignored and a pinned meeting closed."""
        entry = self.open_one()
        held = []
        real_end = web_chat.end

        def end(cid, *a, **k):
            held.append(web_chat._inst_lock("wisp")._is_owned())
            return real_end(cid, *a, **k)

        with mock.patch.object(web_chat, "end", side_effect=end):
            self.sync(datetime.fromisoformat(entry["end"]) + timedelta(hours=et.KEEP_H + 1))
        self.assertEqual(held, [True])
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")

    def test_touched_meeting_thread_waits_for_event_end_and_respects_pin_replying_and_queued(self):
        now_local = NOW.replace(tzinfo=None).isoformat(timespec="seconds")
        future_ev = event(eid="future", start=NOW + timedelta(days=10))
        pin_ev = event(eid="pinned", start=NOW + timedelta(hours=1))
        rep_ev = event(eid="replying", start=NOW + timedelta(hours=1))
        q_ev = event(eid="queued", start=NOW + timedelta(hours=1))
        note_ev = event(eid="noted", start=NOW + timedelta(hours=1))
        self.listed = [future_ev, pin_ev, rep_ev, q_ev, note_ev]
        with mock.patch.object(web_chat, "_now", return_value=now_local):
            events = self.sync()
        for ev, mode in ((future_ev, "turn"), (pin_ev, "pin"), (rep_ev, "replying"), (q_ev, "queued")):
            cid = events[et.key(ev)]["cid"]
            chat = web_chat.load(cid)
            chat["turns"] = [{"role": "user", "content": "notes", "ts": now_local}]
            if mode == "replying":
                chat["state"] = "replying"
            elif mode == "queued":
                chat["queued"] = [{"role": "user", "content": "queued"}]
            web_chat.save(chat)
            if mode == "pin":
                order.set_thread_pin("wisp", cid, True)
        note_cid = events[et.key(note_ev)]["cid"]
        note_row = {"from": "operator", "to": "wisp", "via": messages.BACKGROUND,
                    "thread": note_cid, "settled": False, "ts": now_local, "text": "follow up"}
        with mock.patch.object(messages, "history", return_value=[note_row]):
            # Quiet 6 days: noted thread stays open.
            self.sync(NOW + timedelta(days=6))
            self.assertEqual(web_chat.load(note_cid)["state"], "idle")
            # Quiet 8 days (> 7): noted thread closes, future event has not ended so stays open, guards stay open.
            self.sync(NOW + timedelta(days=8))
        self.assertEqual(web_chat.load(note_cid)["state"], "ended")
        self.assertEqual(web_chat.load(events[et.key(future_ev)]["cid"])["state"], "idle")
        for ev in (pin_ev, rep_ev, q_ev):
            self.assertNotEqual(web_chat.load(events[et.key(ev)]["cid"])["state"], "ended")
        # Once the future event ends, it closes (already quiet > 7 days).
        future_end = datetime.fromisoformat(events[et.key(future_ev)]["end"])
        self.sync(future_end + timedelta(minutes=1))
        self.assertEqual(web_chat.load(events[et.key(future_ev)]["cid"])["state"], "ended")


class OrderTest(Base):
    def test_upcoming_events_follow_the_pins_by_start_and_drop_back_once_over(self):
        def plain(cid, created):
            web_chat.save({"id": cid, "instance": "wisp", "created": created, "state": "idle", "turns": [],
                           "reply": None})
        plain("web-old", "2026-12-01T08:00:00")
        plain("web-new", "2026-12-04T08:30:00")
        plain("web-pin", "2026-11-01T08:00:00")
        order.set_thread_pin("wisp", "web-pin", True)
        self.listed = [event(eid="late", start=NOW + timedelta(hours=8)), event(eid="soon", start=NOW + timedelta(hours=1))]
        events = self.sync()
        late, soon = events[et.key(event(eid="late"))]["cid"], events[et.key(event(eid="soon"))]["cid"]
        with mock.patch.object(et, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            ids = [c["id"] for c in web_chat.threads("wisp")]
            self.assertEqual(ids[:3], ["web-pin", soon, late])
            self.assertEqual(ids[3:], ["web-new", "web-old"])
            clock.now.return_value = NOW + timedelta(hours=3)   # "soon" is over: it sorts by its last update
            ids = [c["id"] for c in web_chat.threads("wisp")]
            self.assertEqual(ids[:2], ["web-pin", late])
            self.assertIn(soon, ids[2:])
        row = next(c for c in web_chat.threads("wisp") if c["id"] == late)
        self.assertEqual(row["event"]["start"], (NOW + timedelta(hours=8)).isoformat(timespec="seconds"))


class MeetingTest(Base):
    def test_a_ready_meeting_of_the_event_is_written_up_in_its_thread_once(self):
        self.listed = [event()]
        (entry,) = self.sync().values()
        meta = {"id": "m1", "account": "work", "event_key": et.key(event())}
        with mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(core, "meetings_grants", return_value=[{"account": "work"}]):
            self.assertEqual(et.meeting_ready(meta), ["wisp"])
            self.assertEqual(et.meeting_ready(meta), [])
        self.assertEqual(self.told[-1][2]["thread"][0], entry["cid"])
        self.assertIn("meeting m1", self.told[-1][1])

    def test_no_note_without_the_meeting_grant_or_the_event(self):
        self.listed = [event()]
        self.sync()
        with mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(core, "meetings_grants", return_value=[{"account": "home"}]):
            self.assertEqual(et.meeting_ready({"id": "m1", "account": "work", "event_key": et.key(event())}), [])
        with mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(core, "meetings_grants", return_value=[{"account": "work"}]):
            self.assertEqual(et.meeting_ready({"id": "m2", "account": "work"}), [])


class SwitchTest(Base):
    def test_off_by_default_and_access_maps_to_the_verb(self):
        from supervisor import app_api
        self.assertFalse(core.event_threads_enabled("wisp"))
        core.set_event_threads_enabled("wisp", True)
        self.assertTrue(core.event_threads_enabled("wisp"))
        self.assertEqual(app_api._access_args("wisp", {"grant": "event_threads", "action": "grant"}),
                         [["event-threads", "wisp", "on"]])
        self.assertEqual(app_api._access_args("wisp", {"grant": "event_threads", "action": "revoke"}),
                         [["event-threads", "wisp", "off"]])

    def test_the_pass_skips_an_instance_switched_off(self):
        with mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(core, "calendar_grants", return_value=[GRANT]), \
                mock.patch.object(et, "sync") as sync:
            et.run_pass(NOW)
            sync.assert_not_called()
            core.set_event_threads_enabled("wisp", True)
            with mock.patch.object(core, "paused_alone", return_value=False):
                et.run_pass(NOW)
            sync.assert_called_once()

    def test_the_app_row_carries_the_event(self):
        from supervisor import app_api
        row = app_api._event_row({"start": "2026-12-04T12:00:00+01:00", "end": "2026-12-04T13:00:00+01:00",
                                  "cancelled": False, "link": None})
        self.assertEqual(set(row), {"start", "end", "cancelled", "link"})
        self.assertIsNone(app_api._event_row(None))

    def test_cli_quiet_survives_turning_event_threads_off(self):
        from supervisor import __main__ as cli
        out = io.StringIO()
        with mock.patch.object(cli, "instance_root"), mock.patch.object(cli, "log"), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["event-threads", "wisp"]), 0)
            self.assertEqual(cli.main(["event-threads", "wisp", "on"]), 0)
            self.assertEqual(cli.main(["event-threads", "wisp", "quiet", "on"]), 0)
            self.assertEqual(cli.main(["event-threads", "wisp", "off"]), 0)
            self.assertTrue(core.event_threads_quiet("wisp"))
            self.assertEqual(cli.main(["event-threads", "wisp", "quiet", "off"]), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "wisp: event threads off · quiet off", "wisp: event threads on · quiet off",
            "wisp: event threads on · quiet on", "wisp: event threads off · quiet on",
            "wisp: event threads off · quiet off"])


class QuietTest(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.f.make(self)
        self.ev = event()
        for p in (mock.patch.object(et, "_listing", side_effect=lambda n, now: (
                      {et.key(self.ev): (GRANT, ME, self.ev)}, {"work/primary"})),
                  mock.patch.object(core, "calendar_grants", return_value=[GRANT]),
                  mock.patch.object(core, "instance_names", return_value=["wisp"]),
                  mock.patch.object(core, "secrets_env", return_value={}),
                  mock.patch("supervisor.autonomy.event_wake"),
                  mock.patch("supervisor.channel.route", return_value=("web", "test")),
                  mock.patch("supervisor.feedback.by_target", return_value={})):
            p.start()
            self.addCleanup(p.stop)
        core.set_event_threads_enabled("wisp", True)
        et.set_quiet("wisp", True)

    def open(self):
        et.sync("wisp", NOW)
        return et._read(et._path("wisp"))["events"][et.key(self.ev)]

    def app_rows(self):
        return json.loads(app_api._threads(SimpleNamespace(device="test"), "wisp").body)["threads"]

    def test_quiet_thread_is_already_hidden_when_its_chat_file_first_appears(self):
        save = web_chat.save

        def check_after_save(chat):
            save(chat)
            self.assertEqual(web._rail_chats(["wisp"])["wisp"]["threads"], [])

        with mock.patch.object(web_chat, "save", side_effect=check_after_save) as saved:
            self.open()
        saved.assert_called_once()

    def test_hidden_from_lists_and_digest_until_a_broker_message_arrives(self):
        entry = self.open()
        cid = entry["cid"]
        self.assertIs(entry["hidden"], True)
        self.assertEqual(web_chat.chats("wisp"), [])
        self.assertEqual(self.app_rows(), [])
        other = web_chat.new_thread("wisp", "", "Regular thread")
        self.assertNotIn(cid, str(web_chat._api_messages(other)))
        self.assertEqual(web_chat.feed("wisp", cid)["chat"]["id"], cid)

        cycle = broker.Broker("wisp", self.f.project, {}, self.f.project / "broker.log")
        read = cycle.call("read_thread", {"id": cid})
        self.assertTrue(read["ok"], read)
        self.assertIn("The operator sees this thread only if you write in it.", read["result"])
        self.assertIn("send nothing and end your work", read["result"])
        self.assertNotIn("say so in one line", read["result"])
        sent = cycle.call("send_message", {"to": "operator", "text": "Ask about the timeline.", "conversation": cid})
        self.assertTrue(sent["ok"], sent)
        row = next(c for c in self.app_rows() if c["id"] == cid)
        self.assertTrue(row["unread"])
        self.assertIn(cid, str(web_chat._api_messages(other)))
        self.assertIn(cid, [c["id"] for c in web._rail_chats(["wisp"])["wisp"]["threads"]])
        self.assertNotIn("hidden", self.open())
        self.assertIn(cid, [c["id"] for c in web_chat.threads("wisp")])

    def test_bug197_repeat_topic_in_thread_receipt_includes_the_web_id_and_all_talk_ids(self):
        cid = self.open()["cid"]
        chat = web_chat.load(cid)
        chat["talks"] = ["api-first", "api-second"]
        web_chat.save(chat)
        cycle = broker.Broker(chat["instance"], self.f.project, {}, self.f.project / "broker.log")
        args = {"to": "operator", "text": "The report is ready.", "conversation": cid, "topic": "example"}
        self.assertTrue(cycle.call("read_thread", {"id": "api-first"})["ok"])
        with mock.patch.object(pushes, "PUSH_TOPIC_HOURS", 4), mock.patch.object(pushes, "PUSH_HOLD", False):
            first = cycle.call("send_message", args)
            self.assertTrue(first["ok"], first)
            sent = cycle.call("send_message", {**args, "conversation": "api-second"})
        self.assertTrue(sent["ok"], sent)
        self.assertIn("delivered to the operator's inbox; no notification:", sent["result"])
        self.assertIn("sent as a note as part of the thread", sent["result"])
        ids = sent["result"].split("; thread_ids ")[1].split(";")[0].split()
        self.assertEqual(set(ids), {cid, "api-first", "api-second"})
        self.assertEqual([row["thread"] for row in messages.history() if row["to"] == "operator"], [cid, cid])

    def test_settled_prepare_move_cancel_and_recording_notes_never_list_push_or_count(self):
        with (mock.patch("supervisor.webpush.notify") as notify,
              mock.patch("supervisor.webpush.can_wake", return_value=False),
              mock.patch.object(core, "meetings_grants", return_value=[{"account": "work"}])):
            web_alerts.forward_new()                   # subscribe before any notes are written
            entry = self.open()
            self.ev = event(start=NOW + timedelta(hours=5))
            self.open()
            self.ev["status"] = "cancelled"
            self.open()
            self.assertEqual(et.meeting_ready({"id": "m1", "account": "work", "event_key": et.key(self.ev)}), ["wisp"])
            self.assertEqual(web_alerts.forward_new(), 0)
            notify.assert_not_called()
        prepare, moved, cancelled, ready = messages.history()
        self.assertIn("Event thread.", prepare["text"])
        for row, text in ((moved, "Event moved"), (cancelled, "Event cancelled"), (ready, "is ready")):
            self.assertIn(text, row["text"])
            self.assertIn("send nothing", row["text"])
        self.assertTrue(all(row["settled"] and row["thread"] == entry["cid"] for row in messages.history()))
        self.assertEqual(web_chat.pending_notes("wisp"), [])
        self.assertEqual(web_seen.unread_conversations("test", "wisp"), {"from": False})
        self.assertEqual(web_seen.badge("test"), 0)
        self.assertEqual(self.app_rows(), [])

    def test_bug198_preparation_is_supervisor_inbox_work_and_stays_a_settled_thread_note(self):
        entry = self.open()
        cid = entry["cid"]
        self.ev = event(start=NOW + timedelta(hours=5), status="cancelled")
        cancelled = self.open()
        self.ev = event(start=NOW + timedelta(hours=4))
        restored = self.open()
        self.ev = event(start=NOW + timedelta(hours=6))
        moved = self.open()
        rows = messages.history()
        self.assertEqual(len(rows), 4)
        feed = web_chat.feed("wisp", cid)
        for row, event_entry in zip(rows, (entry, cancelled, restored, moved)):
            file = row["file"]
            self.assertTrue(file.endswith("-from-supervisor-events.md"))
            text = (self.f.root / "inbox" / file).read_text()
            self.assertTrue(text.startswith("From: supervisor (event preparation)\n"))
            self.assertIn(f"Event-Start: {event_entry['start']}\n", text)
            self.assertIn(f"Conversation: {cid} («Review e1»)\n", text)
            self.assertTrue(text.endswith(row["text"] + "\n"))
            self.assertEqual((row["from"], row["kind"], row["settled"], row["thread"]),
                             ("operator", "message", True, cid))
            item = next(item for item in feed["items"] if item.get("file") == file)
            self.assertEqual((item["type"], item["text"], item["cancellable"]), ("later", row["shown"], False))
            self.assertFalse(metrics.answers_operator({"inbox": [file]}))
        with self.assertRaisesRegex(web_chat.Refused, "can't be taken back"):
            web_chat.uncycle("wisp", ME, file=rows[0]["file"])
        ordinary, _ = web_chat.background("wisp", ME, "Please check the room.", [], cid=cid)
        self.assertTrue(ordinary.endswith("-from-operator.md"))
        self.assertTrue((self.f.root / "inbox" / ordinary).read_text().startswith("From: operator\n"))
        self.assertTrue(metrics.answers_operator({"inbox": [ordinary]}))

    def test_operator_message_reveals_even_if_taken_back(self):
        cid = self.open()["cid"]
        file, _ = web_chat.background("wisp", ME, "What should I ask?", [], cid=cid)
        self.assertEqual([c["id"] for c in self.app_rows()], [cid])
        messages.cancel("wisp", file)
        self.assertEqual([c["id"] for c in self.app_rows()], [cid])

    def test_operator_turn_from_a_direct_link_reveals_before_the_reply(self):
        cid = self.open()["cid"]
        with mock.patch.object(web_chat, "_start") as start:
            web_chat.send("wisp", ME, "What should I ask?", [], cid=cid)
        start.assert_called_once_with(cid)
        row, = self.app_rows()
        self.assertEqual((row["id"], row["state"], row["unread"]), (cid, "replying", False))

    def test_pin_reveals_permanently_even_after_unpin(self):
        cid = self.open()["cid"]
        order.set_thread_pin("wisp", cid, True)
        self.assertTrue(self.app_rows()[0]["pinned"])
        order.set_thread_pin("wisp", cid, False)
        self.assertEqual([c["id"] for c in self.app_rows()], [cid])

    def test_switching_quiet_off_reveals_only_open_threads_for_events_still_to_end(self):
        cid = self.open()["cid"]
        clock = datetime.fromisoformat(self.ev["end"]["dateTime"])
        with mock.patch.object(et, "datetime", wraps=datetime) as time:
            time.now.return_value = clock
            et.set_quiet("wisp", False)
            self.assertEqual(self.app_rows(), [])
            time.now.return_value = clock - timedelta(minutes=1)
            et.set_quiet("wisp", False)
        self.assertEqual([c["id"] for c in self.app_rows()], [cid])
        et.set_quiet("wisp", True)
        self.assertEqual([c["id"] for c in self.app_rows()], [cid])

    def test_tidy_closes_untouched_hidden_threads_without_archiving_them_in_the_list(self):
        cid = self.open()["cid"]
        end = datetime.fromisoformat(self.ev["end"]["dateTime"])
        with mock.patch.object(web_chat, "_post", return_value=(404, {"error": {"type": "not_found"}})):
            et.sync("wisp", end + timedelta(hours=et.KEEP_H))
        self.assertEqual(web_chat.load(cid)["state"], "ended")
        et.sync("wisp", end + timedelta(days=et.FORGET_DAYS + 1))
        # bug (review, 2026-12-10): every list read the whole message log for good after the first quiet event
        with mock.patch.object(messages, "history", side_effect=AssertionError("read for a closed thread")):
            self.assertEqual(web_chat.chats("wisp"), [])


class ReviewFixesTest(Base):
    """2026-12-04 review: a failed note or a failed pass never opens an event's thread twice; a calendar not read
    never closes a thread on stale times; an instance deleted mid-pass never stops the loop."""

    def test_a_note_that_could_not_be_left_keeps_the_thread_and_is_left_at_the_next_pass(self):
        self.listed = [event()]
        with mock.patch.object(messages, "deliver_event_preparation", side_effect=OSError("inbox full")):
            (entry,) = self.sync().values()
        self.assertTrue(entry["unprepared"])
        self.assertEqual(len(web_chat.chats("wisp")), 1)
        (entry,) = self.sync().values()
        self.assertNotIn("unprepared", entry)
        self.assertEqual(len(self.told), 1)
        self.assertEqual(len(web_chat.chats("wisp")), 1)   # the bug opened a second thread here

    def test_a_pass_that_fails_after_opening_keeps_what_it_opened(self):
        self.listed = [event()]
        with mock.patch.object(et, "_tidy", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            et.sync("wisp", NOW)
        self.assertEqual(len(et._read(et._path("wisp"))["events"]), 1)
        self.sync()
        self.assertEqual(len(web_chat.chats("wisp")), 1)

    def test_a_calendar_not_read_closes_nothing(self):
        self.listed = [event()]
        (entry,) = self.sync().values()
        later = datetime.fromisoformat(entry["end"]) + timedelta(hours=et.KEEP_H, minutes=1)
        self.listed, self.read = [], set()
        (entry,) = self.sync(later).values()
        self.assertEqual(web_chat.load(entry["cid"])["state"], "idle")
        self.assertFalse(entry.get("closed"))

    def test_an_instance_deleted_mid_pass_never_stops_the_loop(self):
        core.set_event_threads_enabled("wisp", True)
        with mock.patch.object(core, "instance_names", return_value=["wisp", "other"]), \
                mock.patch.object(core, "paused_alone", return_value=False), \
                mock.patch.object(core, "event_threads_enabled", return_value=True), \
                mock.patch.object(et, "sync", side_effect=[SystemExit("no instance wisp"), None]) as sync:
            et.run_pass(NOW)
        self.assertEqual(sync.call_count, 2)


if __name__ == "__main__":
    unittest.main()

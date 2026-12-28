"""The apps' Calendar section (calendar_view, docs/app-api.md §28): every shown calendar of every signed-in account as
one agenda, each event tied to the selected instance's thread; opening, preparing and muting from it."""
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from supervisor import app_api, calendar as gcal, calendar_view as cv, event_threads as et, google, meetings, web_chat
from supervisor import calendar_proposals
from supervisor.tests.test_event_threads import GRANT, ME, NOW, Base, event

WORK_CALS = [{"id": "me@example.com", "title": "Work", "color": "#4285f4", "primary": True},
             {"id": "team@group.calendar.google.com", "title": "Team", "color": "#0b8043", "primary": False}]
HOME_CALS = [{"id": "me@home.com", "title": "Home", "color": None, "primary": True}]


class CalendarBase(Base):
    def setUp(self):
        super().setUp()
        cv._cache.clear()
        self.events = {
            ("work", "me@example.com"): [event("e1"), event("solo", attendees=[]),
                                          {**event("allday"), "start": {"date": "2026-12-05"},
                                           "end": {"date": "2026-12-06"}},
                                          event("s_1", start=NOW + timedelta(hours=5), recurringEventId="s",
                                                iCalUID="s@google.com",
                                                originalStartTime={"dateTime": (NOW + timedelta(hours=5)).isoformat()})],
            ("work", "team@group.calendar.google.com"): [event("e1")],     # the same invitation again
            ("home", "me@home.com"): [event("h1", start=NOW + timedelta(hours=1),
                                            hangoutLink="https://meet.google.com/abc-defg-hij")],
        }
        self.reads = []
        cals = {"work": WORK_CALS, "home": HOME_CALS, "broken": google.AccountError("sign-in expired")}

        def account(alias, secrets):
            def require(scope):
                return SimpleNamespace(alias=alias, address=ME if alias == "work" else f"me@{alias}.com")
            return SimpleNamespace(require=require)

        def calendars(acct):
            found = cals[acct.alias]
            if isinstance(found, Exception):
                raise found
            return found

        def events(acct, cal_id, t0, t1):
            self.reads.append((acct.alias, cal_id, t0, t1))
            return self.events[(acct.alias, cal_id)], False

        def one(acct, cal_id, event_id):
            for ev in self.events.get((acct.alias, cal_id), []):
                if ev["id"] == event_id:
                    return ev
            raise gcal.NotVisible("gone")

        for target, name, value in [(google, "accounts", lambda: {a: {} for a in cals}), (google, "Account", account),
                                    (cv, "calendars", calendars), (gcal, "events", events), (gcal, "event", one),
                                    (cv, "log", lambda msg: None), (meetings, "list_meetings", lambda: []),
                                    (calendar_proposals, "listing", lambda: [])]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def listing(self, **kw):
        with mock.patch.object(cv, "datetime", wraps=datetime) as dt:
            dt.now.return_value = NOW
            return cv.listing("wisp", NOW.date().isoformat(), (NOW.date() + timedelta(days=1)).isoformat(), **kw)

    def row(self, listing, eid):
        return next(e for e in listing["events"] if e["event_id"] == eid)


class ListingTest(CalendarBase):
    def test_every_shown_calendar_of_every_account_once_per_event_by_start_and_a_broken_account_named(self):
        out = self.listing()
        self.assertEqual(out["accounts"], 3)
        self.assertEqual([e["event_id"] for e in out["events"]], ["h1", "e1", "solo", "s_1", "allday"])
        self.assertEqual({(a, c) for a, c, _, _ in self.reads}, set(self.events))
        _, _, t0, t1 = self.reads[0]
        self.assertEqual((t0, t1), (datetime(2026, 12, 4).astimezone(), datetime(2026, 12, 6).astimezone()))
        self.assertEqual(out["problems"], [{"account": "broken", "message": "sign-in expired"}])
        e1 = self.row(out, "e1")
        self.assertEqual({k: e1[k] for k in ("account", "calendar_id", "calendar", "color", "people", "response",
                                             "all_day", "recurring", "muted", "thread_id", "meeting_id")},
                         {"account": "work", "calendar_id": "me@example.com", "calendar": "Work", "color": "#4285f4",
                          "people": ["Ann"], "response": "accepted", "all_day": False, "recurring": False,
                          "muted": False, "thread_id": None, "meeting_id": None})
        self.assertNotIn("series", e1)
        allday = self.row(out, "allday")
        self.assertEqual((allday["start"], allday["end"], allday["all_day"]), ("2026-12-05", "2026-12-06", True))
        self.assertEqual(self.row(out, "h1")["join_url"], "https://meet.google.com/abc-defg-hij")
        self.assertTrue(self.row(out, "s_1")["recurring"])

    def test_the_window_is_read_once_a_minute_unless_fresh(self):
        self.listing()
        n = len(self.reads)
        self.listing()
        self.assertEqual(len(self.reads), n)
        self.listing(fresh=True)
        self.assertEqual(len(self.reads), 2 * n)

    def test_a_recording_tied_to_the_event_is_linked_the_latest_one(self):
        key = et.key(event("e1"))
        with mock.patch.object(meetings, "list_meetings", return_value=[{"id": "m-new", "event_key": key},
                                                                       {"id": "m-old", "event_key": key},
                                                                       {"id": "m-none"}]):
            self.assertEqual(self.row(self.listing(), "e1")["meeting_id"], "m-new")

    def test_pending_proposals_in_the_window_only(self):
        def proposal(pid, start, state="pending"):
            return {"id": pid, "instance": "wisp", "tool": "calendar_create", "state": state, "account": "work",
                    "calendar": "primary", "calendar_name": "Work", "attendees": [], "before": {}, "summary": "",
                    "created_at": NOW.isoformat(), "expires_at": (NOW + timedelta(hours=24)).isoformat(),
                    "request": {"body": {"summary": "Lunch", "start": {"dateTime": start.isoformat()},
                                         "end": {"dateTime": (start + timedelta(hours=1)).isoformat()}}}}
        rows = [proposal("a" * 32, NOW + timedelta(hours=3)), proposal("b" * 32, NOW + timedelta(days=5)),
                proposal("c" * 32, NOW + timedelta(hours=3), state="approved")]
        with mock.patch.object(calendar_proposals, "listing", return_value=rows):
            (p,) = self.listing()["proposals"]
        self.assertEqual((p["id"], p["headline"], p["title"], p["calendar"], p["all_day"]),
                         ("a" * 32, "Create event", "Lunch", "work/Work", False))

    def test_bad_windows_are_refused(self):
        for start, end in [("2026-12-10", "2026-12-01"), ("x", None), ("2026-01-01", "2026-12-31")]:
            with self.subTest(start=start, end=end), self.assertRaises(cv.Invalid):
                cv.window(start, end)
        self.assertEqual(cv.window(None, None, date(2026, 12, 4)), (date(2026, 12, 4), date(2026, 12, 17)))


class EventDetailsTest(unittest.TestCase):
    def row(self, **fields):
        return cv._row("work", ME, WORK_CALS[0], event(**fields))

    def test_operator_response_is_mapped_once(self):
        for status, expected in [("tentative", "maybe"), ("needsAction", "not answered"), ("declined", "declined"),
                                 ("accepted", "accepted"), ("unknown", None)]:
            with self.subTest(status=status):
                row = self.row(attendees=[{"email": ME, "self": True, "responseStatus": status}])
                self.assertEqual(row["response"], expected)
        self.assertIsNone(self.row(attendees=[])["response"])
        self.assertIsNone(self.row(attendees=[], organizer={"email": ME, "self": True})["response"])

    def test_guests_sorted_before_the_cap_and_all_people_counted(self):
        guests = [{"email": f"guest{i}@example.com", "displayName": f"Guest {i:03}", "responseStatus": "accepted"}
                  for i in reversed(range(144))]
        guests.extend([{"displayName": "Zed", "responseStatus": "tentative"},
                       {"displayName": "betty", "responseStatus": "tentative", "optional": True},
                       {"displayName": "Cara", "responseStatus": "needsAction"},
                       {"displayName": "Devon", "responseStatus": "declined"},
                       {"email": ME.upper(), "responseStatus": "declined"},
                       {"email": "lead@example.com", "responseStatus": "unrecognized"}])
        organizer = {"email": "LEAD@example.com", "displayName": "Lead"}
        row = self.row(attendees=guests, organizer=organizer)
        self.assertEqual(len(row["attendees"]), 100)
        self.assertEqual(row["attendee_counts"], dict(total=150, accepted=144, declined=2, maybe=2, not_answered=1))
        self.assertEqual(row["organizer"], dict(name="Lead", email="LEAD@example.com", me=False))
        self.assertEqual(row["attendees"][:2], [
            dict(name=None, email="lead@example.com", response=None, organizer=True, optional=False, me=False),
            dict(name=None, email=ME.upper(), response="declined", organizer=False, optional=False, me=True),
        ])
        self.assertEqual([a["name"] for a in row["attendees"][2:]], [f"Guest {i:03}" for i in range(98)])
        self.assertEqual(row["people"], [f"Guest {i:03}" for i in reversed(range(124, 144))])
        tail = self.row(attendees=guests[-6:] + [{"displayName": "Alex", "responseStatus": "unrecognized"}],
                        organizer=organizer)["attendees"][2:]
        self.assertEqual([(a["name"], a["response"], a["optional"]) for a in tail],
                         [("betty", "maybe", True), ("Zed", "maybe", False), ("Cara", "not answered", False),
                          ("Alex", None, False), ("Devon", "declined", False)])

    def test_rooms_are_separate_and_hidden_flags_respect_the_organizer(self):
        rooms = [{"email": "room@example.com", "displayName": "Blue Room", "resource": True},
                 *[{"email": f"room{i}@example.com", "resource": True} for i in range(12)]]
        row = self.row(attendees=rooms, guestsCanSeeOtherGuests=False)
        self.assertEqual(row["rooms"], ["Blue Room"] + [f"room{i}@example.com" for i in range(9)])
        self.assertEqual((row["attendees"], row["attendee_counts"]["total"], row["people"]), ([], 0, []))
        self.assertTrue(row["attendees_hidden"])
        own = dict(organizer={"email": ME.upper()}, guestsCanSeeOtherGuests=False)
        row = self.row(**own)
        self.assertEqual(row["organizer"], dict(name=None, email=ME.upper(), me=True))
        self.assertFalse(row["attendees_hidden"])
        self.assertTrue(self.row(attendeesOmitted=True, **own)["attendees_hidden"])

    def test_outside_text_is_cleaned_and_bounded(self):
        marks = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\x00\x1f\x7f\x85"
        row = self.row(summary=f"  A{marks}  {'t' * 200}", location=f"  B{marks}  {'l' * 300}",
                       organizer={"displayName": f"  A{marks}  B "},
                       attendees=[{"displayName": f"C{marks}  D", "email": f"e{marks}@example.com"},
                                  {"resource": True, "displayName": f"Meeting{marks}  Room"}],
                       attachments=[{"title": f"Plan{marks}  👩‍💻", "fileUrl": "https://example.com/plan"}],
                       description=f"Keep{marks}\tthis\nline")
        self.assertEqual((row["title"], row["location"]), ("A " + "t" * 198, "B " + "l" * 298))
        self.assertEqual(row["organizer"], dict(name="A B", email=None, me=False))
        self.assertEqual((row["attendees"][0]["email"], row["people"], row["rooms"]),
                         ("e@example.com", ["C D"], ["Meeting Room"]))
        self.assertEqual(row["attachments"], [{"title": "Plan 👩‍💻", "url": "https://example.com/plan"}])
        self.assertEqual(row["description"], "Keep\tthis\nline")

    def test_description_formats_html_and_shows_actual_destinations(self):
        row = self.row(description='<p>One &amp; two</p><script>hidden</script><style>hidden</style>'
                                   '<ul><li><a href="http://example.com/actual">https://example.com/other</a></li>'
                                   '<li><a href="https://example.com/">https://example.com/</a> and '
                                   '<a href="javascript:alert(1)">label</a></li></ul><br><br><br>Done')
        self.assertEqual(row["description"], "One & two\n• https://example.com/other (http://example.com/actual)"
                                             "\n• https://example.com/ and label\n\nDone")
        self.assertFalse(row["description_cut"])
        self.assertFalse(self.row(description="x" * 4000)["description_cut"])
        row = self.row(description="<p>" + ("x" * 4001) + "</p>")
        self.assertEqual((row["description"], row["description_cut"]), ("x" * 4000, True))

    def test_links_are_checked_without_expanding_join_services(self):
        meet = "https://meet.google.com/abc-defg-hij"
        other = "https://video.example.com/meeting"
        page = "https://calendar.google.com/calendar/event?eid=fixture"
        row = self.row(conferenceData={"entryPoints": [{"entryPointType": "video", "uri": other}]}, htmlLink=page,
                       attachments=[{"fileUrl": f"https://example.com/{i}"} for i in range(12)])
        self.assertEqual((row["join_url"], row["meeting_url"], row["event_url"]), (None, other, page))
        self.assertEqual(row["attachments"], [dict(title="example.com", url=f"https://example.com/{i}") for i in range(10)])
        row = self.row(hangoutLink=other, location=meet)
        self.assertEqual((row["join_url"], row["meeting_url"]), (meet, meet))
        for url in ("javascript:alert(1)", "http://www.google.com/calendar/event",
                    "https://user:pass@www.google.com/calendar/event", "https://www.google.com/a\x00b",
                    "https://www.google.com/a b", "https://www.google.com\\a", "https://www.google.com:bad/a",
                    "https://[broken", "https:///no-host", "https://www.google.com/" + "a" * 2048):
            with self.subTest(url=url):
                row = self.row(hangoutLink=url, htmlLink=url, attachments=[{"fileUrl": url}])
                self.assertEqual((row["meeting_url"], row["event_url"], row["attachments"]), (None, None, []))
        self.assertIsNone(self.row(htmlLink="https://www.google.com.example.com/calendar/event")["event_url"])


class MalformedEventTest(CalendarBase):
    def test_wrong_types_in_one_event_leave_it_and_other_events_visible(self):
        self.events[("work", "me@example.com")].append(
            event("odd", summary=17, location=["room"], description={"text": "invalid"}, organizer=["invalid"],
                  attendees=[None, "invalid", {"email": ["invalid"], "displayName": "Sam", "responseStatus": {}}],
                  conferenceData={"entryPoints": [42, {"entryPointType": "video", "uri": []}]},
                  hangoutLink=42, htmlLink=["invalid"], attachments={"bad": "type"}, originalStartTime="invalid",
                  end={"dateTime": "invalid"}))
        self.events[("work", "me@example.com")].append(
            {**event("empty", attendees={"bad": "type"}, organizer={"email": {"bad": "type"}},
                     conferenceData=["invalid"]), "start": "invalid"})
        listing = self.listing()
        self.assertIn("e1", [row["event_id"] for row in listing["events"]])
        row = self.row(listing, "odd")
        self.assertEqual((row["title"], row["end"]), ("(no title)", row["start"]))
        for key in ("organizer", "response", "join_url", "meeting_url", "event_url", "description", "location"):
            self.assertIsNone(row[key], key)
        self.assertEqual(row["attendees"], [dict(name="Sam", email=None, response=None,
                                                 organizer=False, optional=False, me=False)])
        self.assertEqual((row["attachments"], row["description_cut"]), ([], False))
        empty = self.row(listing, "empty")
        self.assertEqual((empty["start"], empty["attendees"], empty["organizer"]), ("", [], None))


class SharedCalendarTest(unittest.TestCase):
    def test_on_a_shared_calendar_the_operator_is_their_address_not_the_calendar(self):
        team = "team@group.calendar.google.com"
        ev = event("t", organizer={"email": team, "self": True}, guestsCanSeeOtherGuests=False, attendees=[
            {"email": team, "displayName": "Team", "self": True, "responseStatus": "accepted"},
            {"email": ME, "responseStatus": "declined"}])
        row = cv._row("work", ME, WORK_CALS[1], ev)
        self.assertEqual((row["response"], row["organizer"]["me"], row["attendees_hidden"]), ("declined", False, True))
        self.assertEqual([(a["email"], a["me"]) for a in row["attendees"]], [(team, False), (ME, True)])
        self.assertEqual(row["people"], [])


class DescriptionTest(unittest.TestCase):
    def test_addresses_in_angle_brackets_are_kept_not_read_as_tags(self):
        url = "https://teams.microsoft.com/l/meetup-join/19%3a?a=1"
        self.assertEqual(cv._description(f"Join<{url}>\nAnn <ann@example.com>")[0],
                         f"Join<{url}>\nAnn <ann@example.com>")
        self.assertEqual(cv._description(f"<p>Join <{url}></p>")[0], f"Join <{url}>")

    def test_a_link_shows_where_a_browser_would_go(self):
        evil, good = "https://evil.example/a", "https://good.example/b"
        for html, text in [
                (f'<a href="{evil}" href="{good}">{good}</a>', f"{good} ({evil})"),
                (f'<a href=" {evil} ">{good}</a>', f"{good} ({evil})"),
                (f'<p><a href="{evil}"></a>See</p>', f"{evil} See"),
                (f"<table><tr><td>{evil}</td><td>{good}</td></tr></table>", f"{evil} {good}"),
                ("<p>https://example.com/a?x=1&region=eu&copy=2</p>", "https://example.com/a?x=1&region=eu&copy=2")]:
            with self.subTest(html=html):
                self.assertEqual(cv._description(html)[0], text)

    def test_a_join_link_keeps_a_parameter_that_looks_like_an_entity(self):
        url = "https://us02web.zoom.us/j/81234567890?region=eu&copy=2"
        row = cv._row("work", ME, WORK_CALS[0], event("z", description=f"Join: {url}"))
        self.assertEqual((row["join_url"], row["meeting_url"]), (url, url))

    def test_words_in_angle_brackets_are_not_html(self):
        for text in ("Deploy the <script> tag, then check logs", "Read the <notes> and bring <agenda>"):
            self.assertEqual(cv._description(text)[0], text)

    def test_an_address_too_long_to_keep_whole_is_left_out(self):
        self.assertEqual(cv._description("Join https://example.com/" + "a" * 8000), ("Join", True))

    def test_a_cut_never_leaves_half_an_address(self):
        url = "https://example.com/" + "a" * 300
        text, cut = cv._description("x " * 1995 + url + " tail")
        self.assertTrue(cut and text.endswith(url))
        self.assertEqual(cv._cut(url + " tail", 300), url)
        self.assertEqual(cv._cut("ab cd", 3), "ab")

    def test_a_plain_address_keeps_parameters_that_look_like_entities(self):
        text = "https://example.com/a?x=1&region=eu&copy=2"
        self.assertEqual(cv._description(text)[0], text)
        self.assertEqual(cv._description("Q&amp;A &lt;3")[0], "Q&A <3")

    def test_a_location_on_two_lines_keeps_its_words_apart(self):
        self.assertEqual(cv._line("1 High Street\nLondon\tUK"), "1 High Street London UK")


class ThreadTest(CalendarBase):
    def test_opening_an_event_records_it_like_the_pass_and_the_pass_never_opens_a_second(self):
        out = cv.open_thread("wisp", "work", "me@example.com", "e1", False)
        self.assertTrue(out["opened"])
        self.assertFalse(out["prepared"])
        chat = web_chat.load(out["thread_id"])
        self.assertEqual((chat["title"], out["title"]), ("Review e1", "Review e1"))
        (name, text, kw) = self.told[-1]
        self.assertIn("opened this thread from their Calendar", text)
        self.assertIn(gcal.handle("work", "primary", "e1"), text)   # granted: the instance can read it
        self.assertIn("Nothing is asked now", text)
        self.assertEqual(self.row(self.listing(), "e1")["thread_id"], out["thread_id"])
        again = cv.open_thread("wisp", "work", "team@group.calendar.google.com", "e1", False)
        self.assertEqual((again["thread_id"], again["opened"]), (out["thread_id"], False))
        self.listed = [event("e1")]
        self.sync()
        self.assertEqual(len(web_chat.chats("wisp")), 1)
        self.assertEqual(len(self.told), 1)

    def test_prepare_asks_the_instance_in_the_existing_thread(self):
        self.listed = [event("e1")]
        (entry,) = self.sync().values()
        out = cv.open_thread("wisp", "work", "me@example.com", "e1", True)
        self.assertEqual((out["thread_id"], out["opened"], out["prepared"]), (entry["cid"], False, True))
        self.assertIn("Prepare it now", self.told[-1][1])
        self.assertEqual(len(self.told), 2)

    def test_an_event_of_a_calendar_not_granted_carries_its_details_and_no_handle(self):
        out = cv.open_thread("wisp", "home", "me@home.com", "h1", True)
        self.assertTrue(out["opened"] and out["prepared"])
        text = self.told[-1][1]
        self.assertIn("not granted to you", text)
        self.assertIn("https://meet.google.com/abc-defg-hij", text)
        self.assertNotIn("calendar_event", text)
        entry = et._read(et._path("wisp"))["events"][et.key(event("h1"))]
        self.assertIsNone(entry["handle"])
        self.assertTrue(entry["manual"])

    def test_a_solo_event_opened_by_hand_is_not_called_cancelled_by_the_pass(self):
        out = cv.open_thread("wisp", "work", "me@example.com", "solo", False)
        self.listed = [event("solo", attendees=[])]
        (entry,) = self.sync().values()
        self.assertFalse(entry["cancelled"])
        self.assertEqual(entry["cid"], out["thread_id"])
        self.assertEqual(len(self.told), 1)

    def test_a_thread_the_operator_ended_is_replaced_by_a_new_one(self):
        first = cv.open_thread("wisp", "work", "me@example.com", "e1", False)
        web_chat.end(first["thread_id"])
        self.assertIsNone(self.row(self.listing(), "e1")["thread_id"])
        second = cv.open_thread("wisp", "work", "me@example.com", "e1", False)
        self.assertTrue(second["opened"])
        self.assertNotEqual(second["thread_id"], first["thread_id"])

    def test_an_event_no_longer_there_or_a_calendar_not_shown_is_gone(self):
        with self.assertRaises(cv.Gone):
            cv.open_thread("wisp", "work", "me@example.com", "nope", False)
        with self.assertRaises(cv.Gone):
            cv.open_thread("wisp", "work", "other@example.com", "e1", False)
        with self.assertRaises(cv.Invalid):
            cv.open_thread("wisp", "nobody", "me@example.com", "e1", False)
        with self.assertRaises(cv.Invalid):
            cv.open_thread("wisp", "work", "", "e1", False)


class MuteTest(CalendarBase):
    def test_a_muted_series_opens_no_thread_and_shows_muted_until_unmuted(self):
        occ = self.events[("work", "me@example.com")][3]
        self.assertEqual(cv.mute("wisp", "work", "me@example.com", "s_1", True), {"muted": True})
        self.assertTrue(self.row(self.listing(), "s_1")["muted"])
        self.listed = [occ]
        self.assertEqual(self.sync(), {})
        cv.mute("wisp", "work", "me@example.com", "s_1", False)
        self.assertFalse(self.row(self.listing(), "s_1")["muted"])
        self.assertEqual(len(self.sync()), 1)

    def test_a_single_event_cannot_be_muted(self):
        with self.assertRaises(cv.Invalid):
            cv.mute("wisp", "work", "me@example.com", "e1", True)


class ApiTest(CalendarBase):
    def call(self, method, path, body=b""):
        req = SimpleNamespace(method=method, target=path, path=path.partition("?")[0], body=body, headers={}, device="d", local=False)
        with mock.patch.object(app_api, "device", return_value="d"), \
                mock.patch.object(app_api.web, "_names", return_value=["wisp"]), \
                mock.patch.object(app_api, "_who", return_value="op"):
            return app_api.route(req)

    def test_routes_answer_and_refuse_with_the_api_envelope(self):
        import json
        ok = self.call("GET", "/app/v1/calendar/wisp?from=2026-12-04&to=2026-12-05")
        self.assertEqual(ok.status, 200, ok.body)
        self.assertEqual(json.loads(ok.body)["from"], "2026-12-04")
        bad = self.call("GET", "/app/v1/calendar/wisp?from=2026-12-05&to=2026-12-01")
        self.assertEqual(bad.status, 400)
        opened = self.call("POST", "/app/v1/calendar/wisp/thread",
                           json.dumps({"account": "work", "calendar_id": "me@example.com", "event_id": "e1",
                                       "prepare": False}).encode())
        self.assertEqual(opened.status, 200, opened.body)
        self.assertTrue(json.loads(opened.body)["thread_id"].startswith("web-"))
        gone = self.call("POST", "/app/v1/calendar/wisp/thread",
                         json.dumps({"account": "work", "calendar_id": "me@example.com", "event_id": "x"}).encode())
        self.assertEqual(gone.status, 404)
        muted = self.call("POST", "/app/v1/calendar/wisp/mute",
                          json.dumps({"account": "work", "calendar_id": "me@example.com", "event_id": "s_1",
                                      "muted": True}).encode())
        self.assertEqual((muted.status, json.loads(muted.body)), (200, {"muted": True}))
        nobody = self.call("GET", "/app/v1/calendar/ghost")
        self.assertEqual(nobody.status, 404)


class ReviewFixesTest(CalendarBase):
    """Review 2026-12-14 of the Calendar section's server side."""

    def test_an_all_day_event_opened_by_hand_spans_its_days_not_one_hour(self):
        out = cv.open_thread("wisp", "work", "me@example.com", "allday", False)
        entry = et._read(et._path("wisp"))["events"][et.key(event("allday"))]
        self.assertEqual((entry["start"], entry["end"]),
                         (datetime(2026, 12, 5).astimezone().isoformat(timespec="seconds"),
                          datetime(2026, 12, 6).astimezone().isoformat(timespec="seconds")))
        self.assertEqual(web_chat.load(out["thread_id"])["state"], "idle")

    def test_a_past_event_opened_by_hand_is_not_closed_at_the_next_pass(self):
        past = event("past", start=NOW - timedelta(days=3))
        self.events[("work", "me@example.com")].append(past)
        with mock.patch.object(et, "datetime", wraps=datetime) as dt:
            dt.now.return_value = NOW
            out = cv.open_thread("wisp", "work", "me@example.com", "past", False)
        self.sync(NOW + timedelta(hours=1))
        self.assertEqual(web_chat.load(out["thread_id"])["state"], "idle")
        self.sync(NOW + timedelta(hours=et.KEEP_H, minutes=1))   # untouched: closes KEEP_H after it was opened
        self.assertEqual(web_chat.load(out["thread_id"])["state"], "ended")

    def test_reusing_a_thread_takes_the_grant_as_it_is_now(self):
        cv.open_thread("wisp", "home", "me@home.com", "h1", False)
        home = {"account": "home", "calendar": "primary", "name": "Home"}
        with mock.patch.object(et.core, "calendar_grants", return_value=[GRANT, home]):
            cv.open_thread("wisp", "home", "me@home.com", "h1", True)
        entry = et._read(et._path("wisp"))["events"][et.key(event("h1"))]
        self.assertEqual(entry["handle"], gcal.handle("home", "primary", "h1"))
        self.assertIn(gcal.handle("home", "primary", "h1"), self.told[-1][1])
        self.assertNotIn("not granted to you", self.told[-1][1])

    def test_a_quiet_thread_the_instance_wrote_in_is_listed_before_the_pass_clears_it(self):
        out = cv.open_thread("wisp", "work", "me@example.com", "e1", False)
        with et._locked("wisp") as st:
            st["events"][et.key(event("e1"))]["hidden"] = True
        self.assertIsNone(self.row(self.listing(), "e1")["thread_id"])
        cv._cache.clear()
        chat = web_chat.load(out["thread_id"])
        chat["turns"] = [{"role": "user", "content": "notes", "ts": "2026-12-04T10:00:00"}]
        web_chat.save(chat)
        self.assertEqual(self.row(self.listing(), "e1")["thread_id"], out["thread_id"])

    def test_an_all_day_event_outside_the_asked_days_is_left_out(self):
        self.events[("home", "me@home.com")].append(
            {**event("before"), "start": {"date": "2026-12-03"}, "end": {"date": "2026-12-04"}})
        ids = [e["event_id"] for e in self.listing()["events"]]
        self.assertNotIn("before", ids)
        self.assertIn("allday", ids)

    def test_dates_at_the_edge_of_the_calendar_are_refused_not_a_500(self):
        for start, end in [("9999-12-31", None), ("9999-12-31", "9999-12-31")]:
            with self.subTest(start=start, end=end), self.assertRaises(cv.Invalid):
                cv.window(start, end)


if __name__ == "__main__":
    unittest.main()

"""Upcoming meetings in the Mac app's suggestion window and the desk app's day window."""
import json
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from supervisor import app_api, calendar as gcal, core, google, meeting_upcoming as mu

NOW = datetime(2026, 12, 4, 9, 0).astimezone()


def event(eid, start, me, minutes=30, others=True, **extra):
    attendees = [{"email": me, "self": True, "responseStatus": "accepted"}]
    if others:
        attendees.append({"email": "ann@example.com", "responseStatus": "accepted"})
    ev = {"id": eid, "iCalUID": f"{eid}@google.com", "summary": f"  Sync   {eid} ", "status": "confirmed",
          "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(minutes=minutes)).isoformat()},
          "attendees": attendees}
    ev.update(extra)
    return ev


class UpcomingTest(unittest.TestCase):
    def setUp(self):
        mu._cache.clear()
        self.calendars = {
            "work": [event("a", NOW + timedelta(minutes=5), "me@work.com"),
                     event("alone", NOW + timedelta(minutes=10), "me@work.com", others=False),
                     event("old", NOW - timedelta(minutes=40), "me@work.com", minutes=120)],
            "home": [event("a", NOW + timedelta(minutes=5), "me@home.com"),     # the same invitation on both
                     event("b", NOW - timedelta(minutes=5), "me@home.com")],
            "broken": RuntimeError("token expired"),
        }
        self.reads = []

        def account(alias, secrets):
            return SimpleNamespace(require=lambda scope: SimpleNamespace(alias=alias, address=f"me@{alias}.com"))

        def events(acct, cal_id, t0, t1):
            self.reads.append((acct.alias, cal_id, t0, t1))
            found = self.calendars[acct.alias]
            if isinstance(found, Exception):
                raise found
            return found, False

        for target, name, value in [(google, "accounts", lambda: {a: {} for a in self.calendars}),
                                    (google, "Account", account), (gcal, "events", events),
                                    (core, "secrets_env", lambda: {}), (mu, "log", lambda msg: None)]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_relevant_meetings_in_the_window_once_each_by_start(self):
        found = mu.upcoming(NOW)
        self.assertEqual([e["title"] for e in found], ["Sync b", "Sync a"])
        self.assertEqual(found[1], {"key": "a@google.com|", "title": "Sync a",
                                    "start": (NOW + timedelta(minutes=5)).isoformat(timespec="seconds"),
                                    "end": (NOW + timedelta(minutes=35)).isoformat(timespec="seconds"),
                                    "account": "home", "join_url": None})
        self.assertEqual({(alias, cal) for alias, cal, _, _ in self.reads},
                         {("work", "primary"), ("home", "primary"), ("broken", "primary")})
        _, _, t0, t1 = self.reads[0]
        self.assertEqual((t0, t1), (NOW - timedelta(minutes=15), NOW + timedelta(minutes=30)))

    def test_the_calendars_are_read_at_most_once_a_minute(self):
        mu.upcoming(NOW)
        mu.upcoming(NOW)
        self.assertEqual(len(self.reads), 3)
        with mock.patch.object(mu.time, "monotonic", return_value=mu.time.monotonic() + 61):
            mu.upcoming(NOW)
        self.assertEqual(len(self.reads), 6)

    def test_remaining_today_includes_overlapping_meetings_and_excludes_midnight(self):
        midnight = datetime(2026, 12, 5).astimezone()
        self.calendars["work"] += [
            event("underway", NOW - timedelta(hours=5), "me@work.com", minutes=360),
            event("ended", NOW - timedelta(hours=1), "me@work.com", minutes=60),
            event("late", midnight - timedelta(minutes=1), "me@work.com"),
            event("tomorrow", midnight, "me@work.com"),
        ]
        self.assertEqual(mu.today_end(NOW), midnight)
        until, found = mu.remaining_today(NOW)
        self.assertEqual(until, midnight)
        self.assertEqual([e["title"] for e in found],
                         ["Sync underway", "Sync old", "Sync b", "Sync a", "Sync late"])
        self.assertTrue(all((t0, t1) == (NOW, midnight) for _, _, t0, t1 in self.reads))

    def test_midnight_uses_the_offset_of_the_next_date(self):
        try:
            with mock.patch.dict(os.environ, {"TZ": "Europe/Rome"}):
                mu.time.tzset()
                now = datetime(2026, 3, 29).astimezone()
                midnight = mu.today_end(now)
                self.assertEqual(midnight.isoformat(), "2026-03-30T00:00:00+02:00")
                self.assertEqual(midnight - now, timedelta(hours=23))
        finally:
            mu.time.tzset()

    def test_window_caches_are_separate(self):
        _, day = mu.remaining_today(NOW)
        short = mu.upcoming(NOW)
        self.assertEqual([e["title"] for e in day], ["Sync old", "Sync b", "Sync a"])
        self.assertEqual([e["title"] for e in short], ["Sync b", "Sync a"])
        self.assertEqual(mu.remaining_today(NOW)[1], day)
        self.assertEqual(mu.upcoming(NOW), short)
        self.assertEqual(len(self.reads), 6)

    def test_day_cache_expires_at_midnight(self):
        midnight = mu.today_end(NOW)
        before = midnight - timedelta(seconds=10)
        self.calendars = {"work": [event("late", before, "me@work.com", minutes=1)]}
        with mock.patch.object(mu.time, "monotonic", return_value=100):
            self.assertEqual(len(mu.remaining_today(before)[1]), 1)
        self.calendars = {"work": [event("next", midnight, "me@work.com")]}
        with mock.patch.object(mu.time, "monotonic", return_value=110):
            _, found = mu.remaining_today(midnight)
        self.assertEqual([e["title"] for e in found], ["Sync next"])
        self.assertEqual(len(self.reads), 2)

    def test_day_cache_drops_a_meeting_that_has_ended(self):
        self.calendars = {"work": [event("ending", NOW - timedelta(seconds=30), "me@work.com", minutes=1)]}
        with mock.patch.object(mu.time, "monotonic", return_value=100):
            self.assertEqual(len(mu.remaining_today(NOW)[1]), 1)
        with mock.patch.object(mu.time, "monotonic", return_value=130):
            self.assertEqual(mu.remaining_today(NOW + timedelta(seconds=30))[1], [])
        self.assertEqual(len(self.reads), 1)

    def test_upcoming_rows_include_join_links(self):
        meet = "https://meet.google.com/abc-defg-hij"
        zoom = "https://us02web.zoom.us/j/1234"
        teams = "https://teams.microsoft.com/l/meetup-join/123?context=one&anon=true"
        tel = "tel:+15550101000"
        long_url = "https://zoom.us/j/" + "1" * (2049 - len("https://zoom.us/j/"))
        cases = [
            ("hangoutLink", {"hangoutLink": meet, "location": zoom}, meet),
            ("video entry point", {"conferenceData": {"entryPoints": [
                {"entryPointType": "phone", "uri": tel}, {"entryPointType": "video", "uri": zoom}]}}, zoom),
            ("HTML description", {"description": f'<a href="{teams.replace("&", "&amp;")}">Join</a>'}, teams),
            ("location before description", {"location": f"Join ({zoom})", "description": teams}, zoom),
            ("HTTP", {"location": "http://zoom.us/j/1234"}, None),
            ("unknown host", {"description": "https://example.com/x"}, None),
            ("safelinks", {"description": f"https://eur.safelinks.protection.outlook.com/?url={zoom}"}, None),
            ("phone entry point", {"conferenceData": {"entryPoints": [
                {"entryPointType": "phone", "uri": tel}]}}, None),
            ("invalid conference link", {"hangoutLink": "https:///missing-host", "description": teams}, teams),
            ("2048 characters", {"location": long_url[:-1]}, long_url[:-1]),
            ("overlong conference link", {"hangoutLink": long_url}, None),
            ("overlong text link", {"location": long_url}, None),
            # Review 2026-12-04: a video entry point is the organiser's add-on's text, held to the same hosts.
            ("conference link to another site", {"conferenceData": {"entryPoints": [
                {"entryPointType": "video", "uri": "https://example.com/help"}]}, "description": zoom}, zoom),
            # Review 2026-12-04: Zoom's download page and logo came before the join link and won.
            ("download page and logo first", {"description":
                '<img src="https://zoom.us/logo.png"> Get Zoom: https://zoom.us/download '
                f'<a href="{zoom}">Join</a>'}, zoom),
            ("look-alike hosts", {"description": "https://evilzoom.us/j/1 https://meet.google.com.example.org/abc-defg-hij"
                                  " https://user@zoom.us/j/1"}, None),
            ("Webex and Teams meet links", {"location": "https://acme.webex.com/meet/ann"}, "https://acme.webex.com/meet/ann"),
            ("a parenthesis inside the link stays", {"location": "https://zoom.us/j/1?x=(a)"}, "https://zoom.us/j/1?x=(a)"),
        ]
        for name, fields, expected in cases:
            with self.subTest(name=name):
                self.calendars = {"work": [event("call", NOW, "me@work.com", **fields)]}
                row, = mu.read(NOW)
                self.assertEqual(row["join_url"], expected)

    def test_the_join_link_of_either_copy_of_one_invitation(self):
        """Review 2026-12-04: the same invitation on home and work kept home's row, which had no link."""
        zoom = "https://us02web.zoom.us/j/1234"
        self.calendars = {"home": [event("a", NOW, "me@home.com")],
                          "work": [event("a", NOW, "me@work.com", location=zoom)]}
        row, = mu.read(NOW)
        self.assertEqual((row["account"], row["join_url"]), ("home", zoom))

    def test_meetings_sort_by_time_across_a_change_of_offset(self):
        """Review 2026-12-04: sorted by their text, 02:55+02:00 came after 02:05+01:00, which is ten minutes later."""
        from datetime import timezone
        summer, winter = timezone(timedelta(hours=2)), timezone(timedelta(hours=1))
        first = datetime(2026, 10, 25, 2, 55, tzinfo=summer)
        second = datetime(2026, 10, 25, 2, 5, tzinfo=winter)
        self.calendars = {"work": [event("second", second, "me@work.com"), event("first", first, "me@work.com")]}
        with mock.patch.object(mu, "_moment", side_effect=lambda point: datetime.fromisoformat(point["dateTime"])):
            found = mu.read(first)
        self.assertEqual([e["title"] for e in found], ["Sync first", "Sync second"])

    def test_a_slow_read_of_the_day_never_holds_up_the_default_window(self):
        """Review 2026-12-18: one lock for both windows made the Mac app's suggestion wait for the desk's Google read."""
        import threading
        started, release, real = threading.Event(), threading.Event(), mu.read

        def slow(now, *, until=None):
            if until is not None:
                started.set()
                release.wait(10)
            return real(now, until=until)

        with mock.patch.object(mu, "read", slow):
            day = threading.Thread(target=mu.remaining_today, args=(NOW,), daemon=True)
            other = threading.Thread(target=mu.upcoming, args=(NOW,), daemon=True)
            day.start()
            self.assertTrue(started.wait(10))
            other.start()
            other.join(5)
            blocked = other.is_alive()
            release.set()
            day.join(10)
            other.join(10)
        self.assertFalse(blocked)

    def test_the_route_answers_the_events(self):
        with mock.patch.object(mu, "upcoming", return_value=[{"key": "k"}]):
            response = app_api._upcoming_meetings(app_api.Request("GET", "/app/v1/meetings/upcoming", {}))
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body), {"events": [{"key": "k"}]})
        self.assertTrue(any(pattern == r"/meetings/upcoming" for pattern, _ in app_api.ROUTES))

    def test_day_route_includes_midnight(self):
        with mock.patch.object(mu, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            response = app_api._upcoming_meetings(app_api.Request("GET", "/app/v1/meetings/upcoming?until=today", {}))
        self.assertEqual(response.status, 200)
        body = json.loads(response.body)
        self.assertEqual(body["until"], mu.today_end(NOW).isoformat(timespec="seconds"))
        self.assertEqual([e["title"] for e in body["events"]], ["Sync old", "Sync b", "Sync a"])

    def test_bad_until_is_a_bad_request(self):
        for value in ("", "tomorrow", "today&until=tomorrow"):
            with self.subTest(value=value), self.assertRaises(app_api.Refusal) as caught:
                app_api._upcoming_meetings(app_api.Request("GET", f"/app/v1/meetings/upcoming?until={value}", {}))
            self.assertEqual(caught.exception.response.status, 400)
            self.assertEqual(json.loads(caught.exception.response.body)["error"]["code"], "bad_request")
        self.assertEqual(self.reads, [])


if __name__ == "__main__":
    unittest.main()

"""Reminder pages and actions through the paired browser's routes."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from unittest import mock

from supervisor import core, messages, reminder_threads, reminders, web, web_chat, webpush
from supervisor.tests import test_web


class WebRemindersTest(test_web.WebTest):
    def setUp(self):
        super().setUp()
        self.now = datetime.now().astimezone().replace(second=0, microsecond=0)
        self.clock = self.enterContext(mock.patch.object(reminders, "_now", return_value=self.now))
        self.enterContext(mock.patch.object(web, "_names", return_value=["example"]))
        self.enterContext(mock.patch.object(web, "_rail_chats", return_value={}))
        self.cookie = self.paired()

    def get(self, path):
        response = self.req(path, cookie=self.cookie)
        self.assertEqual(response.status, 200, response.body)
        return response.body.decode()

    def post(self, action, *, csrf=True, **fields):
        headers = {"sec-fetch-site": "same-origin", "content-type": "application/x-www-form-urlencoded"}
        if csrf:
            headers["x-csrf-token"] = self.csrf(self.cookie)
        return self.req(f"/action/reminder-{action}", "POST", cookie=self.cookie,
                        headers=headers, body=urlencode(fields).encode())

    def make(self, title, when=timedelta(hours=2), *, instance=None, by="operator", body=""):
        due_at = (self.now + when).astimezone(timezone.utc).isoformat()
        return reminders.create(instance, title, due_at, by=by, body=body)

    def test_rail_visibility_and_due_count_refresh(self):
        url = "/fragment/rail?c=/reminders"
        self.assertNotIn('href="/reminders"', self.get(url))
        core.set_reminders_enabled("example", True)
        fragment = self.get(url)
        self.assertLess(fragment.index(">Chats<"), fragment.index('href="/reminders"'))
        self.assertLess(fragment.index('href="/reminders"'), fragment.index('<details class="manage"'))
        self.assertIn('aria-current="page">Reminders <span class="badge dim" aria-label="0 due">0', fragment)
        core.set_reminders_enabled("example", False)
        row = self.make("Follow up")
        self.assertIn('class="badge dim" aria-label="0 due">0', self.get(url))
        self.clock.return_value = self.now + timedelta(hours=3)
        self.assertIn('class="badge bad" aria-label="1 due">1', self.get(url))
        reminders.finish(row["id"], "done", by="operator")
        # Regression: finishing the last reminder hid the entry, and with it the only way to set a new one.
        self.assertIn('class="badge dim" aria-label="0 due">0', self.get(url))

    def test_sections_metadata_and_push_target(self):
        self.clock.return_value = self.now - timedelta(hours=2)
        due = self.make("Due <call>", timedelta(hours=-1), instance="example", by="example", body="<first>\nsecond")
        self.clock.return_value = self.now
        upcoming = self.make("Upcoming task")
        legacy = self.make("Legacy task", instance="example", by="example")
        with reminders._store(True) as rows:
            rows[legacy["id"]]["notify_operator"] = False
        done = self.make("Finished task")
        reminders.finish(done["id"], "done", by="operator")
        cancelled = self.make("Cancelled task")
        reminders.finish(cancelled["id"], "cancelled", by="operator")
        self.clock.return_value = self.now - timedelta(days=31)
        old = self.make("Old task", timedelta(days=-30))
        reminders.finish(old["id"], "done", by="operator")
        self.clock.return_value = self.now

        page = self.get("/reminders")
        self.assertIn('data-poll="/fragment/rail?c=/reminders"', page)
        self.assertIn('leave empty for no date)<input type="datetime-local" name="due_at">', page)
        self.assertNotIn("<h2>No date</h2>", page)
        self.assertIn('<option value="">None</option><option value="example">example</option>', page)
        self.assertIn('<details class="panel" data-key="finished-reminders">', page)
        self.assertIn("Done/Cancelled (last 30 days)", page)
        self.assertNotIn("Old task", page)
        due_section, rest = page.split("<h2>Due now</h2>")[1].split("<h2>Upcoming</h2>")
        upcoming_section, finished = rest.split('<details class="panel" data-key="finished-reminders">')
        self.assertIn("Due &lt;call&gt;", due_section)
        self.assertIn("&lt;first&gt;\nsecond", due_section)
        self.assertIn("Made by example · Operator notification on", due_section)
        local = datetime.fromisoformat(due["fire_at"]).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        self.assertIn(f'example · <time datetime="{due["fire_at"]}">{local}</time>', due_section)
        self.assertIn(f'id="{upcoming["id"]}"', upcoming_section)
        self.assertIn("Made by you · Operator notification on", upcoming_section)
        self.assertIn("Made by example · Operator notification off", upcoming_section)
        self.assertIn("Finished task", finished)
        self.assertIn("Cancelled task", finished)
        self.assertEqual(finished.count('data-post="/action/reminder-reopen"'), 2)

        target = reminders.reminder_url(done["id"])
        page = self.get(target)
        self.assertIn(f'id="{done["id"]}" data-reminder-target', page)
        self.assertIn('<details class="panel" data-key="finished-reminders" open>', page)
        self.assertIn(f'data-poll="/fragment{target}"', page)
        self.assertIn(f'id="{done["id"]}" data-reminder-target', self.get(f"/fragment{target}"))

    def test_actions_save_and_refresh(self):
        when = (self.now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        self.assertEqual(self.post("create", title="Follow up", due_at=when, instance="example", body="Details").status,
                         200)
        row, = reminders.listing()
        self.assertEqual((row["title"], row["instance"], row["body"], row["created_by"], row["notify_operator"]),
                         ("Follow up", "example", "Details", "operator", True))
        self.assertEqual(row["due_at"], datetime.fromisoformat(when).astimezone().isoformat())
        rid = row["id"]
        page = self.get("/reminders")
        evening = "This evening" if self.now.hour < 19 else "Tomorrow evening"
        labels = ("3 days", "Tomorrow 9:00", f"{evening} 19:00", "1 hour", "3 hours", "15 minutes",
                  "Saturday 9:00", "Monday 9:00", "1 week")
        positions = [page.index(f">{label}</button>") for label in labels]
        positions.append(page.index('Choose date and time… <input type="datetime-local" name="until">'))
        self.assertEqual(positions, sorted(positions))
        self.clock.return_value = self.now.replace(hour=18, minute=59)
        self.assertIn(">This evening 19:00</button>", self.get("/fragment/reminders"))
        self.clock.return_value = self.now.replace(hour=19, minute=0)
        self.assertIn(">Tomorrow evening 19:00</button>", self.get("/fragment/reminders"))
        self.clock.return_value = self.now
        wall = self.now.replace(tzinfo=None)
        for preset, at in (("15m", self.now + timedelta(minutes=15)), ("1h", self.now + timedelta(hours=1)),
                           ("3h", self.now + timedelta(hours=3)),
                           ("tomorrow", (wall + timedelta(days=1)).replace(hour=9, minute=0).astimezone()),
                           ("3d", (wall + timedelta(days=3)).astimezone()),
                           ("1w", (wall + timedelta(days=7)).astimezone())):
            with self.subTest(preset=preset):
                result = self.post("snooze", id=rid, expect_rev=row["rev"], preset=preset)
                self.assertEqual(result.status, 200, result.body)
                row = reminders.get(rid)
                self.assertEqual((row["status"], row["fire_at"]), ("snoozed", at.isoformat()))
        for action, status in (("complete", "done"), ("reopen", "open"), ("cancel", "cancelled"), ("reopen", "open")):
            with self.subTest(action=action, status=status):
                result = self.post(action, id=rid, expect_rev=row["rev"])
                self.assertEqual(result.status, 200, result.body)
                row = reminders.get(rid)
                self.assertEqual(row["status"], status)
        self.assertIn("Follow up", self.get("/fragment/reminders"))

    def test_custom_snooze_saves_a_local_time_and_refuses_empty_or_past_times(self):
        row = self.make("Follow up")
        fields = {"id": row["id"], "expect_rev": row["rev"]}
        wall = self.now.replace(tzinfo=None)
        for value, error in (("", b"give an ISO-8601 date-time"),
                             ((wall - timedelta(hours=1)).isoformat(), b"is not in the future")):
            with self.subTest(until=value):
                refused = self.post("snooze", **fields, until=value)
                self.assertEqual(refused.status, 409, refused.body)
                self.assertIn(error, refused.body)
        at = (wall + timedelta(days=2)).replace(hour=9, minute=0)
        result = self.post("snooze", **fields, until=at.isoformat(timespec="minutes"))
        self.assertEqual(result.status, 200, result.body)
        self.assertEqual(reminders.get(row["id"])["fire_at"], at.astimezone().isoformat())

    def test_every_reminder_button_has_its_own_focus_name(self):
        """Regression: a refresh gave focus back to the first Snooze on the page, so Return snoozed another reminder."""
        import re
        self.make("First")
        self.make("Second")
        names = re.findall(r'<button type="submit"[^>]* data-focus="([^"]+)"', self.get("/reminders"))
        self.assertGreaterEqual(len(names), 24)
        self.assertEqual(len(names), len(set(names)))

    def test_an_undated_reminder_has_its_own_section_and_can_be_snoozed(self):
        self.assertEqual(self.post("create", title="Review the checklist", due_at="").status, 200)
        row, = reminders.listing()
        page = self.get("/reminders")
        upcoming, rest = page.split("<h2>Upcoming</h2>", 1)[1].split("<h2>No date</h2>")
        undated = rest.split("</section>", 1)[0]
        self.assertNotIn("Review the checklist", upcoming)
        self.assertIn("Review the checklist", undated)
        self.assertIn("you · No date", undated)
        for action in ("complete", "snooze", "cancel"):
            self.assertIn(f'data-post="/action/reminder-{action}"', undated)
        self.assertEqual(self.post("snooze", id=row["id"], expect_rev=row["rev"], preset="15m").status, 200)
        page = self.get("/fragment/reminders")
        self.assertNotIn("<h2>No date</h2>", page)
        self.assertIn("Review the checklist", page.split("<h2>Upcoming</h2>", 1)[1].split("</section>", 1)[0])

    def test_reminders_page_links_to_the_open_thread(self):
        agents = self.sup / "agents"
        (agents / "example").mkdir(parents=True)
        row = self.make("Check the draft", instance="example")
        self.assertNotIn("Open thread", self.get("/reminders"))
        with mock.patch.object(core, "INSTANCES", agents), mock.patch.object(web_chat, "SUP_DIR", self.sup), \
                mock.patch.object(webpush, "notify"), mock.patch.object(messages, "deliver_background"):
            fired = datetime.fromisoformat(row["due_at"])
            self.clock.return_value = fired
            reminders.fire_due(fired)
            reminder_threads.run_pass(fired)
            chat, = web_chat.threads("example")
            self.assertIn(f'<a href="/i/example/chat?id={chat["id"]}">Open thread</a>', self.get("/fragment/reminders"))

    def test_own_reminder_page_links_to_the_chosen_instance_thread(self):
        agents = self.sup / "agents"
        (agents / "example" / "shaft").mkdir(parents=True)
        with mock.patch.object(core, "INSTANCES", agents), mock.patch.object(web_chat, "SUP_DIR", self.sup):
            row = self.make("Check the draft")
            row, _ = reminder_threads.open_for(row["id"], "example")
            self.assertIsNone(row["instance"])
            self.assertIn(f'<a href="/i/example/chat?id={row["thread_id"]}">Open thread</a>',
                          self.get("/fragment/reminders"))

    def test_reminders_page_links_plain_web_addresses(self):
        row = self.make("Event https://example.com/title",
                        body='<b>Details</b>\nhttps://example.com/event"onmouseover="alert(1)\njavascript:alert(1)')
        page = self.get("/reminders")
        article = page.split(f'<article class="panel reminder" id="{row["id"]}">', 1)[1].split("</article>", 1)[0]
        self.assertIn('<h3 class="wrap">Event <a href="https://example.com/title"', article)
        self.assertIn('<p class="wrap">&lt;b&gt;Details&lt;/b&gt;\n'
                      '<a href="https://example.com/event&quot;onmouseover=&quot;alert(1)" '
                      'rel="noopener noreferrer" target="_blank">'
                      'https://example.com/event&quot;onmouseover=&quot;alert(1)</a>\njavascript:alert(1)</p>', article)
        self.assertNotIn('href="javascript:', article)

    def test_past_time_is_refused_and_post_requires_csrf(self):
        past = (self.now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        refused = self.post("create", title="Too late", due_at=past)
        self.assertEqual(refused.status, 409)
        self.assertIn(b"is not in the future", refused.body)
        self.assertEqual(reminders.listing(), [])

        row = self.make("Keep open")
        denied = self.post("complete", csrf=False, id=row["id"], expect_rev=row["rev"])
        self.assertEqual(denied.status, 403)
        self.assertEqual(reminders.get(row["id"])["status"], "open")

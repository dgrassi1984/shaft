"""The widget reads one artifact or document through the paired app API."""
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import mock
from urllib.parse import quote

from supervisor import apns, app_api, artifacts, browser, core, docexport, docs, messages_reader, page_draw, web_md, widget_reminders
from supervisor.tests import test_app_api


class WidgetTest(test_app_api.AppTest):
    endpoint = "/app/v1/widget/wisp"
    widget_url = endpoint + "?slug=wish"
    tick_url = endpoint + "/tick"
    state_url = "/app/v1/artifacts/wisp/state?slug=wish"

    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp" / "notes"
        self.page = self.root / "artifacts" / "wish"
        self.page.mkdir(parents=True)
        self.index = self.page / "index.html"
        self.index.write_text("<title>Wishlist</title>")
        self.file = self.page / "widget.json"
        browsers = self.enterContext(TemporaryDirectory())
        self.enterContext(mock.patch.object(browser, "BROWSERS", Path(browsers)))
        artifacts._drawn.clear()
        self.addCleanup(artifacts._drawn.clear)
        self.addCleanup(artifacts._cache.clear)
        apns.refresh_widgets.reset_mock()
        self.reminder_lists = [{"id": "l1", "writable": True}, {"id": "l2", "writable": True}]
        self.reminders = [self.reminder(), self.reminder("ijklmnop-2", "Bread", "l2")]
        self.reader = self.enterContext(mock.patch.object(messages_reader, "call", side_effect=self.read_reminders))

    @staticmethod
    def reminder(identifier="abcdefgh-1", title="Milk", list_id="l1", completed=False):
        return {"id": identifier, "title": title, "list": list_id, "completed": completed}

    def read_reminders(self, op, data=None, **options):
        if op == "reminders-lists":
            return json.dumps({"lists": self.reminder_lists})
        if op == "reminders-items":
            return json.dumps({"items": [r for r in self.reminders
                                         if r["list"] in data["lists"] and r["completed"] == data["done"]]})
        self.assertEqual(op, "reminders-edit")
        self.assertFalse(options["retry"])
        row, = [r for r in self.reminders if r["id"] in data["ids"]]
        self.assertEqual(data["set"], {"completed": True, "expected_title": row["title"]})
        self.assertTrue(data["allowed"] is None or row["list"] in data["allowed"])
        row["completed"] = True
        return json.dumps({"items": [row]})

    def grant_reminders(self, *ids):
        core.set_apple_reminders_grants("wisp", [{"list": key, "name": key} for key in ids])

    def reminder_summary(self, *items):
        summary = {"items": [{"text": title, "reminder": identifier} for title, identifier in items]}
        self.file.write_text(json.dumps(summary))
        return summary

    def edit_calls(self):
        return [call for call in self.reader.call_args_list if call.args[0] == "reminders-edit"]

    def publish(self, summary, *, remove=False):
        data = {"slug": "wish", "op": "remove" if remove else "set", "key": "shaft.widget"}
        if not remove:
            data["json"] = json.dumps(summary)
        return self.api(self.state_url, "POST", data)

    def save_checked(self, value):
        return self.get(self.state_url, method="POST",
                        data={"slug": "wish", "op": "set", "key": "checked", "json": json.dumps(value)})

    def tick_data(self):
        drawn = {"items": [{"text": "Milk", "done": False}], "tickable": True, "tick_labels": ["Milk"]}
        with mock.patch.object(page_draw, "read", return_value=drawn):
            widget = self.get(self.widget_url)
        self.assertEqual(widget["tickable"], ["Milk"])
        self.assertEqual(widget["items"], ["Milk"])
        return {"slug": "wish", "text": "Milk", "rev": widget["rev"]}

    def test_reminder_widget_uses_granted_writable_lists(self):
        self.reminder_summary(("Milk", "ABCDEFGH"), ("Bread", "ijklmnop-2"))
        widget = self.get(self.widget_url)
        self.assertEqual((widget["items"], widget["tickable"], widget["rev"]), (["Milk", "Bread"], [], ""))
        self.reader.assert_not_called()
        self.grant_reminders("l1")
        widget = self.get(self.widget_url)
        self.assertEqual(widget["tickable"], ["Milk"])
        self.assertTrue(widget["rev"].startswith("r."))
        self.assertEqual([call.args[1] for call in self.reader.call_args_list if call.args[0] == "reminders-items"],
                         [{"lists": ["l1"], "done": False}, {"lists": ["l1"], "done": True}])
        self.grant_reminders("*")
        self.reader.reset_mock()
        self.assertEqual(self.get(self.widget_url)["tickable"], ["Milk", "Bread"])
        self.assertEqual([call.args[1] for call in self.reader.call_args_list if call.args[0] == "reminders-items"],
                         [{"lists": ["l1", "l2"], "done": False}])
        self.reminder_lists[0]["writable"] = False
        self.assertEqual(self.get(self.widget_url)["tickable"], ["Bread"])
        self.grant_reminders()
        self.reader.reset_mock()
        data = {"slug": "wish", "text": "Milk", "rev": widget["rev"]}
        self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        self.reader.assert_not_called()

    def test_missing_renamed_and_ambiguous_reminders_refuse_the_tick(self):
        self.grant_reminders("*")
        self.reminder_summary(("Milk", "abcdefgh"), ("Bread", "ijklmnop-2"))
        data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}
        for rows in ([self.reminder(title="Bread")], [], [self.reminder(), self.reminder("abcdefgh-3")]):
            with self.subTest(rows=rows):
                self.reminders = [*rows, self.reminder("ijklmnop-2", "Bread", "l2")]
                got = self.get(self.widget_url)
                self.assertEqual((got["items"], got["tickable"]), (["Milk", "Bread"], ["Bread"]))
                self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        self.assertEqual(self.edit_calls(), [])

    def test_reminder_tick_uses_the_current_publication_and_paired_bearer(self):
        self.grant_reminders("*")
        milk = self.reminder_summary(("Milk", "abcdefgh"))
        bread = self.reminder_summary(("Bread", "abcdefgh"))
        self.file.unlink()
        with mock.patch.object(page_draw, "read", return_value={"published": json.dumps(milk)}) as draw:
            data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}
            self.assertEqual(self.api(self.tick_url, "POST", data, bearer=False).status, 401)
            draw.return_value = {"published": json.dumps(bread)}
            index = self.page / "index.html"
            index.write_text(index.read_text() + "<!-- the list changed -->")
            self.reader.reset_mock()
            self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        self.reader.assert_not_called()

    def test_reminder_tick_uses_full_ids_and_keeps_the_revision_for_the_next_tick(self):
        self.grant_reminders("*")
        self.reminder_summary(("Milk", "abcdefgh"), ("Bread", "ijklmnop"))
        widget = self.get(self.widget_url)
        for text, done, eligible in (("Milk", ["Milk"], ["Bread"]), ("Bread", ["Milk", "Bread"], [])):
            got = self.get(self.tick_url, method="POST", data={"slug": "wish", "text": text, "rev": widget["rev"]})
            self.assertEqual((got["done_items"], got["tickable"], got["rev"]),
                             (done, eligible, widget["rev"] if eligible else ""))
        self.assertEqual([call.args[1]["ids"] for call in self.edit_calls()], [["abcdefgh-1"], ["ijklmnop-2"]])
        self.assertEqual(apns.refresh_widgets.call_count, 2)

    def test_reminder_completed_elsewhere_is_done_and_post_is_successful(self):
        self.grant_reminders("l1")
        self.reminder_summary(("Milk", "abcdefgh"))
        data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}
        self.reminders[0]["completed"] = True
        done = self.get(self.widget_url)
        self.assertEqual((done["items"], done["done_items"], done["tickable"], done["rev"]), ([], ["Milk"], [], ""))
        self.assertEqual(self.get(self.tick_url, method="POST", data=data), done)
        self.assertEqual(self.edit_calls(), [])
        apns.refresh_widgets.assert_called_once_with()

    def test_reminder_tick_marks_the_item_done_even_if_it_is_still_open_after_edit(self):
        self.grant_reminders("l1")
        self.reminder_summary(("Milk", "abcdefgh"))
        data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}

        def repeating(op, request, **options):
            if op == "reminders-edit":
                self.assertFalse(options["retry"])
                return json.dumps({"items": [self.reminders[0]]})
            return self.read_reminders(op, request, **options)

        self.reader.side_effect = repeating
        done = self.get(self.tick_url, method="POST", data=data)
        self.assertEqual((done["items"], done["done_items"], done["tickable"]), ([], ["Milk"], []))
        self.assertEqual(len(self.edit_calls()), 1)

    def test_a_repeating_reminder_is_not_ticked_from_the_widget(self):
        self.grant_reminders("*")
        self.reminder_summary(("Milk", "abcdefgh"), ("Bread", "ijklmnop-2"))
        rev = self.get(self.widget_url)["rev"]
        self.reminders[0]["repeats"] = True
        got = self.get(self.widget_url)
        self.assertEqual((got["items"], got["tickable"]), (["Milk", "Bread"], ["Bread"]))
        self.error(self.api(self.tick_url, "POST", {"slug": "wish", "text": "Milk", "rev": rev}), 409, "changed")
        self.assertEqual(self.edit_calls(), [])

    def test_titles_that_differ_only_in_case_are_not_ticked(self):
        self.grant_reminders("*")
        self.reminder_summary(("Milk", "abcdefgh"), ("milk", "abcdefgh"), ("Bread", "ijklmnop-2"))
        got = self.get(self.widget_url)
        self.assertEqual(got["tickable"], ["Bread"])
        self.error(self.api(self.tick_url, "POST", {"slug": "wish", "text": "Milk", "rev": got["rev"]}), 409, "changed")
        self.assertEqual(self.edit_calls(), [])

    def test_reminder_reader_permission_failure_and_write_failure(self):
        self.grant_reminders("l1")
        self.reminder_summary(("Milk", "abcdefgh"))
        data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}
        self.reader.side_effect = messages_reader.ReaderError("reminders-denied", "Denied")
        self.assertEqual(self.get(self.widget_url)["items"], ["Milk"])
        self.assertEqual(self.get(self.widget_url)["tickable"], [])
        self.error(self.api(self.tick_url, "POST", data), 503, "not_drawn")

        def refused(op, request, **options):
            if op == "reminders-edit":
                raise messages_reader.ReaderError("timeout", "The write outcome is unknown")
            return self.read_reminders(op, request, **options)

        self.reader.side_effect = refused
        self.error(self.api(self.tick_url, "POST", data), 409, "not_ticked")
        self.assertEqual(len(self.edit_calls()), 1)
        apns.refresh_widgets.assert_not_called()

    def test_slow_reader_does_not_hold_get_or_post_open_or_close_the_reader(self):
        self.grant_reminders("l1")
        self.reminder_summary(("Milk", "abcdefgh"))
        data = {"slug": "wish", "text": "Milk", "rev": self.get(self.widget_url)["rev"]}
        with mock.patch.object(widget_reminders, "READ_S", 0.05), mock.patch.object(messages_reader, "close") as close:
            for method in ("GET", "POST"):
                release = Event()

                def slow(op, request, **options):
                    self.assertTrue(release.wait(2))
                    return self.read_reminders(op, request, **options)

                self.reader.reset_mock()
                self.reader.side_effect = slow
                try:
                    if method == "GET":
                        got = self.get(self.widget_url)
                        self.assertEqual((got["items"], got["tickable"], got["rev"]), (["Milk"], [], ""))
                    self.error(self.api(self.tick_url, "POST", data), 503, "not_drawn")
                    self.reader.assert_called_once()
                    close.assert_not_called()
                finally:
                    release.set()
                    self.assertTrue(widget_reminders._reading.acquire(timeout=2))
                    widget_reminders._reading.release()

    def test_reminder_fields_ignore_malformed_values_and_plain_summaries_skip_the_reader(self):
        self.grant_reminders("*")
        for value in (None, {}, [], True, 12345678, "abcdefg", "x" * 201, "abcdefgh\x00", "abcdefgh\x85", "abcdefgh\ud800"):
            with self.subTest(value=value):
                response = self.publish({"items": [{"text": "Milk", "reminder": value}]})
                self.assertEqual(response.status, 200, response.body)
                self.assertEqual(json.loads(self.file.read_text()), {"items": [{"text": "Milk"}]})
                self.assertEqual(self.get(self.widget_url)["tickable"], [])
        self.reader.assert_not_called()

    def test_reminder_titles_use_collapsed_truncated_text_and_duplicate_text_is_ineligible(self):
        self.grant_reminders("*")
        long = "Bread " + "x" * 194
        self.reminders[1]["title"] = "bread\n\t" + "x" * 210
        self.reminder_summary(("Milk", "abcdefgh"), *[(f"Milk {i}", None) for i in range(11)],
                              ("Milk", None), (long, "ijklmnop"))
        got = self.get(self.widget_url)
        self.assertEqual((got["open"], got["items"][0], got["tickable"], got["rev"]), (14, "Milk", [], ""))
        self.reminder_summary((long, "ijklmnop"), ("Milk", "abcdefgh"), ("Milk", "ijklmnop"))
        got = self.get(self.widget_url)
        self.assertEqual(got["tickable"], [long])
        self.error(self.api(self.tick_url, "POST", {"slug": "wish", "text": "Milk", "rev": got["rev"]}), 409, "changed")

    def test_checkbox_tickable_labels_only_include_the_visible_open_items(self):
        rows = [{"text": "Milk", "done": False}, *[{"text": f"Bread {i}", "done": False} for i in range(12)],
                {"text": "Milk", "done": True}]
        drawn = page_draw._checked_answer({"items": rows, "published": None, "publication": False, "boxes": True,
                                           "text": "", "tick_labels": [item["text"] for item in rows[1:-1]]}, "read")
        drawn["tickable"] = True
        with mock.patch.object(page_draw, "read", return_value=drawn):
            got = self.get(self.widget_url)
        self.assertEqual(got["tickable"], [f"Bread {i}" for i in range(11)])
        self.assertEqual((got["open"], got["done"], len(got["items"])), (13, 1, 12))

    def test_tick_commits_all_edits_once_and_returns_the_current_widget(self):
        path = self.page / "state.json"
        path.write_text('{"old":true}')
        data = self.tick_data()
        drawn = {"items": [{"text": "Milk", "done": True}], "tickable": False}
        saved = '{"checked":true,"count":1}'
        replace = artifacts._replace_json

        def replace_once(fd, slug, leaf, value, **kwargs):
            self.assertEqual(path.read_text(), '{"old":true}')
            replace(fd, slug, leaf, value, **kwargs)

        with mock.patch.object(page_draw, "tick", return_value=(saved, drawn)) as tick, \
                mock.patch.object(artifacts, "_replace_json", side_effect=replace_once) as write:
            answer = self.get(self.tick_url, method="POST", data=data)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[2:], ("state.json", saved.encode()))
        self.assertEqual(tick.call_args.args[1:], ('{"old":true}', "Milk"))
        self.assertEqual(path.read_text(), saved)
        self.assertEqual((answer["items"], answer["done_items"], answer["tickable"], answer["rev"]),
                         ([], ["Milk"], [], ""))
        self.assertEqual(answer, self.get(self.widget_url))
        apns.refresh_widgets.assert_called_once_with()
        self.assertFalse(self.file.exists())

    def test_tick_rejects_stale_page_or_state_before_press(self):
        data = self.tick_data()
        with mock.patch.object(page_draw, "tick") as tick:
            self.index.write_text("<title>Shopping</title>")
            self.error(self.api(self.tick_url, "POST", data), 409, "changed")
            data = self.tick_data()
            self.save_checked(False)
            self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        tick.assert_not_called()

    def test_tick_rechecks_state_under_the_writer_lock(self):
        data = self.tick_data()

        def concurrent_save(*_):
            self.save_checked(False)
            apns.refresh_widgets.reset_mock()
            return '{"checked":true}', {"items": [{"text": "Milk", "done": True}]}

        with mock.patch.object(page_draw, "tick", side_effect=concurrent_save):
            self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        self.assertEqual((self.page / "state.json").read_text(), '{"checked":false}')
        apns.refresh_widgets.assert_not_called()

    def test_tick_gives_way_to_a_state_the_instance_writes_without_the_lock(self):
        data = self.tick_data()
        real = artifacts.os.fsync

        def instance_writes(fd):
            real(fd)
            (self.page / "state.json").write_text('{"checked":false,"mine":1}')

        answer = ('{"checked":true}', {"items": [{"text": "Milk", "done": True}]})
        with mock.patch.object(page_draw, "tick", return_value=answer), \
                mock.patch.object(artifacts.os, "fsync", side_effect=instance_writes):
            self.error(self.api(self.tick_url, "POST", data), 409, "changed")
        self.assertEqual((self.page / "state.json").read_text(), '{"checked":false,"mine":1}')
        self.assertEqual(sorted(p.name for p in self.page.glob(".*.tmp")), [])

    def test_tick_refusals_do_not_write_or_refresh(self):
        data = self.tick_data()
        cases = [(page_draw.Changed, 409, "changed"), (page_draw.NotTicked, 409, "not_ticked"),
                 (page_draw.NoBrowser, 503, "not_drawn"), (page_draw.Busy, 503, "not_drawn"),
                 (page_draw.NotDrawn, 503, "not_drawn")]
        for refusal, status, code in cases:
            with self.subTest(code=code), mock.patch.object(page_draw, "tick", side_effect=refusal("Milk")):
                self.error(self.api(self.tick_url, "POST", data), status, code)
        self.assertFalse((self.page / "state.json").exists())
        self.assertFalse(self.file.exists())
        apns.refresh_widgets.assert_not_called()

    def test_tick_requires_a_paired_bearer_and_string_fields(self):
        data = self.tick_data()
        self.error(self.api(self.tick_url, "POST", data, bearer=False), 401, "unpaired")
        self.error(self.api(self.tick_url, "POST", {**data, "text": []}), 400, "bad_request")

    @mock.patch.object(page_draw, "read", return_value={"items": [{"text": "Milk", "done": False},
                                                                  {"text": "Bread", "done": True}]})
    def test_page_without_widget_file_shows_the_drawn_list(self, read):
        self.assertEqual(self.get(self.widget_url),
                         {"kind": "artifact", "title": "Wishlist", "text": "", "items": ["Milk"],
                          "done_items": ["Bread"], "open": 1, "done": 1,
                          "updated": app_api.stamp(self.index.stat().st_mtime), "problem": "", "reason": "", "tickable": [], "rev": ""})
        read.assert_called_once()
        self.assertEqual(read.call_args.args[1], "{}")
        self.assertFalse(self.file.exists())

    @mock.patch.object(page_draw, "read", return_value={"text": "Milk and Bread."})
    def test_page_without_a_list_shows_text(self, read):
        self.assertEqual(self.get(self.widget_url),
                         {"kind": "artifact", "title": "Wishlist", "text": "Milk and Bread.", "items": [],
                          "done_items": [], "open": None, "done": None,
                          "updated": app_api.stamp(self.index.stat().st_mtime), "problem": "", "reason": "", "tickable": [], "rev": ""})

    @mock.patch.object(page_draw, "read")
    def test_page_publication_wins_when_valid(self, read):
        for published, expected in (('{"text":"Shopping"}', "Shopping"), ('{"text":1}', "Milk")):
            with self.subTest(published=published):
                artifacts._drawn.clear()
                read.return_value = {"published": published, "text": "Milk"}
                got = self.get(self.widget_url)
                self.assertEqual((got["text"], got["tickable"], got["rev"]), (expected, [], ""))

    def test_empty_page_and_document_and_page_without_a_browser(self):
        got = self.get(self.widget_url)
        self.assertEqual((got["reason"], got["tickable"], got["rev"]), ("no_browser", [], ""))
        with mock.patch.object(page_draw, "read", return_value={"text": "", "items": []}):
            self.assertEqual(self.get(self.widget_url)["reason"], "empty")
        (self.root / "docs" / "shop.md").write_text("")
        self.assertEqual(self.get(self.endpoint + "?path=shop.md")["reason"], "empty")

    @mock.patch.object(page_draw, "read", side_effect=page_draw.NotDrawn("the page took too long"))
    def test_failed_draw_is_503_also_over_an_older_summary(self, read):
        self.error(self.api(self.widget_url), 503, "not_drawn")
        self.assertEqual(self.publish({"text": "Shopping"}).status, 200)
        older = self.index.stat().st_mtime - 60
        os.utime(self.file, (older, older))
        artifacts._drawn.clear()
        self.error(self.api(self.widget_url), 503, "not_drawn")      # never the old list as if it were current
        self.assertEqual(read.call_count, 2)
        artifacts._drawn.clear()
        read.side_effect = page_draw.NoBrowser("no shared Chromium")
        self.assertEqual(self.get(self.widget_url)["text"], "Shopping")

    @mock.patch.object(page_draw, "read")
    def test_a_page_changed_after_its_summary_is_read_again(self, read):
        self.file.write_text('{"text":"Shopping"}')
        before = self.file.stat()
        self.index.write_text("<title>Wishlist</title><p>Milk</p>")
        newer = before.st_mtime + 60
        os.utime(self.index, (newer, newer))
        read.return_value = {"text": "Milk"}
        self.assertEqual(self.get(self.widget_url)["text"], "Milk")
        read.assert_called_once()
        self.index.write_text("<title>Wishlist</title><p>Bread</p>")
        os.utime(self.index, (newer + 60, newer + 60))
        read.return_value = {"text": "Bread", "published": '{"text":"Milk and Bread"}'}
        self.assertEqual(self.get(self.widget_url)["text"], "Milk and Bread")
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.file.read_text(), '{"text":"Shopping"}')
        self.assertEqual(self.file.stat().st_mtime_ns, before.st_mtime_ns)

    @mock.patch.object(page_draw, "read")
    def test_newer_widget_file_skips_the_draw(self, read):
        self.file.write_text('{"text":"Shopping"}')
        newer = self.index.stat().st_mtime + 60
        os.utime(self.file, (newer, newer))
        self.assertEqual(self.get(self.widget_url)["text"], "Shopping")
        read.assert_not_called()

    @mock.patch.object(artifacts, "time")
    @mock.patch.object(page_draw, "read", return_value={"text": "Milk"})
    def test_draw_cache_expires_on_state_page_or_time_change(self, read, clock):
        clock.monotonic.return_value = 10
        self.get(self.widget_url)
        self.get(self.widget_url)
        read.assert_called_once()
        self.save_checked(True)
        self.get(self.widget_url)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(json.loads(read.call_args.args[1]), {"checked": True})
        self.index.write_text("<title>Wishlist</title><p>Bread</p>")
        self.get(self.widget_url)
        self.assertEqual(read.call_count, 3)
        self.assertIn("<p>Bread</p>", read.call_args.args[0])
        clock.monotonic.return_value += artifacts.DRAWN_S
        self.get(self.widget_url)
        self.assertEqual(read.call_count, 4)

    @mock.patch.object(page_draw, "read", return_value={"text": "Milk"})
    def test_saving_state_refreshes_widgets_after_a_draw(self, read):
        other = self.page.parent / "shopping"
        other.mkdir()
        (other / "index.html").write_text("<title>Shopping</title>")
        self.save_checked(False)
        apns.refresh_widgets.assert_not_called()
        self.get(self.widget_url)
        self.get(self.state_url, method="POST",
                 data={"slug": "shopping", "op": "set", "key": "checked", "json": "true"})
        apns.refresh_widgets.assert_not_called()
        self.save_checked(True)
        apns.refresh_widgets.assert_called_once_with()

    @mock.patch.object(page_draw, "read", return_value={"published": '{"text":"Milk"}'})
    def test_widget_read_leaves_saved_state_alone(self, read):
        state = self.page / "state.json"
        self.get(self.widget_url)
        self.assertFalse(state.exists())
        self.save_checked(True)
        before = state.read_bytes(), state.stat().st_mtime_ns
        self.assertEqual(self.get(self.widget_url)["text"], "Milk")
        self.assertEqual(json.loads(read.call_args.args[1]), {"checked": True})
        self.assertEqual((state.read_bytes(), state.stat().st_mtime_ns), before)

    def test_a_page_that_failed_is_left_alone_for_a_while(self):
        url = self.endpoint + "?slug=wish"
        with mock.patch("supervisor.page_draw.read", side_effect=page_draw.NotDrawn("the page took too long")) as read, \
                mock.patch("supervisor.artifacts.time.monotonic", return_value=1000.0) as clock:
            for _ in range(3):
                self.error(self.api(url), 503, "not_drawn")
            self.assertEqual(read.call_count, 1)
            self.get(self.state_url, method="POST", data={"slug": "wish", "op": "set", "key": "checked", "json": "1"})
            self.error(self.api(url), 503, "not_drawn")
            self.assertEqual(read.call_count, 2)
            clock.return_value += artifacts.FAILED_S
            self.error(self.api(url), 503, "not_drawn")
            self.assertEqual(read.call_count, 3)
            read.side_effect = page_draw.Busy("other pages were being read")
            clock.return_value += artifacts.FAILED_S
            self.error(self.api(url), 503, "not_drawn")
            self.error(self.api(url), 503, "not_drawn")
            self.assertEqual(read.call_count, 5)          # not this page's fault: tried each time

    def test_an_empty_publication_does_not_hide_the_list(self):
        found = {"published": "{}", "items": [{"text": "Milk", "done": False}], "text": ""}
        with mock.patch("supervisor.page_draw.read", return_value=found):
            self.assertEqual(self.get(self.endpoint + "?slug=wish")["items"], ["Milk"])

    def test_a_long_drawn_list_is_not_held_to_the_size_of_a_file(self):
        rows = [{"text": "x" * 200, "done": False}] * 500
        with mock.patch("supervisor.page_draw.read", return_value={"published": None, "items": rows, "text": ""}):
            self.assertEqual(self.get(self.endpoint + "?slug=wish")["open"], 500)

    def test_page_publication_keeps_state_and_version_and_only_refreshes_on_change(self):
        self.get(self.state_url, method="POST", data={"slug": "wish", "op": "set", "key": "checked", "json": "true"})
        state = self.get(self.state_url)
        state_file = self.page / "state.json"
        state_stamp = state_file.stat().st_mtime_ns
        before = artifacts.summary("wisp", "wish")
        revision = artifacts.state_revision("wisp", "wish")
        summary = {"text": " Shopping\n today ", "items": [{"text": " Milk "}, {"text": "Bread", "done": True}],
                   "views": ["ignored"]}
        response = self.publish(summary)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), state)
        self.assertEqual(json.loads(state_file.read_text()), {"checked": True})
        self.assertEqual(json.loads(self.file.read_text()),
                         {"text": "Shopping today", "items": [{"text": "Milk"},
                                                             {"text": "Bread", "done": True}]})
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.endpoint + "?slug=wish"),
                         {"kind": "artifact", "title": "Wishlist", "text": "Shopping today", "items": ["Milk"],
                          "done_items": ["Bread"], "open": 1, "done": 1,
                          "updated": app_api.stamp(self.file.stat().st_mtime), "problem": "", "reason": "", "tickable": [], "rev": ""})
        after = artifacts.summary("wisp", "wish")
        self.assertEqual((after["version"], after["mtime"]), (before["version"], before["mtime"]))
        apns.refresh_widgets.reset_mock()
        self.file.write_text(json.dumps(summary))      # The same summary written with different formatting.
        original = self.file.stat()
        self.assertEqual(self.publish(summary).status, 200)
        self.assertEqual((self.file.stat().st_ino, self.file.stat().st_mtime_ns),
                         (original.st_ino, original.st_mtime_ns))
        apns.refresh_widgets.assert_not_called()
        self.assertEqual(json.loads(self.publish(None, remove=True).body), state)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.publish(None, remove=True).status, 200)
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.state_url), state)
        self.assertEqual(state_file.stat().st_mtime_ns, state_stamp)
        self.assertEqual(artifacts.state_revision("wisp", "wish"), revision)

    def test_the_web_page_uses_the_same_widget_store(self):
        cookie = self.paired()
        data = {"slug": "wish", "op": "set", "key": "shaft.widget", "json": '{"items":[{"text":"Milk"}]}'}
        response = self.req("/artifacts/wisp/state", "POST", cookie=cookie, body=json.dumps(data).encode(),
                            headers={"content-type": "application/json", "sec-fetch-site": "same-origin",
                                     "x-csrf-token": self.csrf(cookie)})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), self.get(self.state_url))
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["items"], ["Milk"])
        apns.refresh_widgets.assert_called_once_with()

    def test_invalid_publications_leave_both_files_alone(self):
        self.assertEqual(self.publish({"text": "Milk"}).status, 200)
        apns.refresh_widgets.reset_mock()
        before = self.file.read_bytes()
        for value in (None, [], {"text": 1}, {"text": "x" * 301}, {"items": {}}, {"items": [None]},
                      {"items": [{"text": ""}]}, {"items": [{"text": "x" * 201}]},
                      {"items": [{"text": "Milk", "done": 1}]}, {"items": [{"text": "Milk"}] * 501},
                      {"views": " " * artifacts.MAX_WIDGET}, {"text": "\ud800"}):
            with self.subTest(value=repr(value)[:80]):
                self.error(self.publish(value), 400, "bad_request")
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse((self.page / "state.json").exists())
        apns.refresh_widgets.assert_not_called()

    def test_bad_widget_file_reports_a_problem_and_suppresses_markdown_fallback(self):
        (self.page / "index.html").unlink()
        (self.page / "index.md").write_text("- [ ] Milk\n")
        outside = self.root / "summary.json"
        outside.write_text('{"text":"outside"}')
        self.file.symlink_to(outside)
        for bad in (None, b" " * (artifacts.MAX_WIDGET + 1), b"{bad", b'{"items": [1]}', b"[" * 2000):
            with self.subTest(bad=str(bad)[:70]):
                if bad is not None:
                    self.file.unlink()
                    self.file.write_bytes(bad)
                got = self.get(self.endpoint + "?slug=wish")
                self.assertTrue(got["problem"])
                self.assertEqual((got["text"], got["items"], got["open"], got["done"]), ("", [], None, None))
        self.file.unlink()
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["items"], ["Milk"])
        self.file.write_text('{"items":[]}')
        got = self.get(self.endpoint + "?slug=wish")
        self.assertEqual((got["items"], got["open"], got["done"]), ([], 0, 0))

    def test_markdown_list_counts_every_item_and_uses_the_operator_title(self):
        doc = self.root / "docs" / "shop.md"
        doc.write_text("# Shopping\n\n- [x] Bread\n- [ ] **Milk**\n"
                       + "".join(f"- [ ] Item {i}\n- [x] Bread {i}\n" for i in range(15)))
        self.get("/app/v1/docs/wisp/rename", method="POST", data={"path": "shop.md", "title": "Groceries"})
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.endpoint + "?path=shop.md"),
                         {"kind": "document", "title": "Groceries", "text": "",
                          "items": ["Milk", *[f"Item {i}" for i in range(11)]],
                          "done_items": ["Bread", *[f"Bread {i}" for i in range(11)]], "open": 16, "done": 16,
                          "updated": app_api.stamp(doc.stat().st_mtime), "problem": "", "reason": "", "tickable": [], "rev": ""})

    def test_artifact_rename_and_delete_refresh_the_widget(self):
        self.get("/app/v1/artifacts/wisp/rename", method="POST", data={"slug": "wish", "title": "Groceries"})
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["title"], "Groceries")
        apns.refresh_widgets.assert_called_once_with()
        self.get("/app/v1/artifacts/wisp/delete", method="POST", data={"slug": "wish"})
        self.assertEqual(apns.refresh_widgets.call_count, 2)
        self.error(self.api(self.endpoint + "?slug=wish"), 404, "gone")

    def test_document_save_restore_and_delete_refresh_the_widget(self):
        def action(op, **data):
            return self.get(f"/app/v1/docs/wisp/{op}", method="POST", data={"path": "shop.md", **data})

        one = action("save", text="- [ ] Milk", sha="none")
        two = action("save", text="- [x] Milk", sha=one["sha"])
        versions = self.get("/app/v1/docs/wisp/versions?path=shop.md")["versions"]
        first = next(v for v in versions if v["sha"] == one["sha"])
        restored = action("restore", id=first["id"], sha=two["sha"])
        self.assertEqual(self.get(self.endpoint + "?path=shop.md")["items"], ["Milk"])
        action("delete", sha=restored["sha"])
        self.error(self.api(self.endpoint + "?path=shop.md"), 404, "gone")
        self.assertEqual(apns.refresh_widgets.call_count, 4)

    def test_deck_and_word_widgets_leave_artifact_version_and_mtime_alone(self):
        deck = self.page.parent / "show"
        (deck / "slides").mkdir(parents=True)
        (deck / "deck.json").write_text('{"v":1,"title":"Show","size":"16:9","order":["one"]}')
        (deck / "slides" / "one.html").write_text('<section id="one"><h2>One</h2></section>')
        word = self.page.parent / "word"
        word.mkdir()
        (word / "Plan.docx").write_bytes(docexport.docx("Milk", "Plan"))
        for slug, title in (("show", "Show"), ("word", "Plan")):
            with self.subTest(slug=slug):
                url = self.endpoint + "?slug=" + slug
                before = artifacts.summary("wisp", slug)
                self.assertEqual(self.get(url), {"kind": "artifact", "title": title, "text": "", "items": [],
                                                 "done_items": [], "open": None, "done": None, "updated": None,
                                                 "problem": "", "reason": "no_summary", "tickable": [], "rev": ""})
                path = self.page.parent / slug / "widget.json"
                path.write_text('{"text":"Milk"}')
                os.utime(path, (before["mtime"] + 60, before["mtime"] + 60))
                self.assertEqual(self.get(url)["text"], "Milk")
                after = artifacts.summary("wisp", slug)
                self.assertEqual((after["version"], after["mtime"]), (before["version"], before["mtime"]))

    def test_a_document_saved_while_it_is_read_is_read_again(self):
        (self.root / "docs" / "shop.md").write_text("- [ ] Milk\n")
        real = docs.sharing_source
        with mock.patch.object(docs, "sharing_source", side_effect=[docs.Refused("changed"), real("wisp", "shop.md")]):
            self.assertEqual(self.get(self.endpoint + "?path=shop.md")["items"], ["Milk"])
        with mock.patch.object(docs, "sharing_source", side_effect=docs.Refused("changed")):
            self.error(self.api(self.endpoint + "?path=shop.md"), 409, "refused")

    def test_a_markdown_page_over_the_document_limit_reports_a_problem(self):
        page = self.root / "artifacts" / "long"
        page.mkdir()
        (page / "index.md").write_text("- [ ] Milk\n" + "x" * docs.MAX_BYTES)
        got = self.get(self.endpoint + "?slug=long")
        self.assertIn("more than", got["problem"])
        self.assertIsNone(got["open"])

    def test_auth_parameters_and_missing_targets(self):
        for query in ("", "slug=", "path=", "slug=wish&path=", "slug=wish&slug=wish", "path=shop.md&x=1",
                      "slug=" + quote("../wish", safe=""), "path=" + quote("../summary.md", safe="")):
            with self.subTest(query=query):
                self.error(self.api(self.endpoint + "?" + query), 400, "bad_request")
        self.error(self.api(self.endpoint + "?slug=missing"), 404, "gone")
        self.error(self.api("/app/v1/widget/tundra?slug=wish"), 404, "gone")
        self.error(self.api("/app/v1/widget"), 404, "not_found")
        (self.root / "outside.md").write_text("outside")
        (self.root / "docs" / "link.md").symlink_to(self.root / "outside.md")
        self.error(self.api(self.endpoint + "?path=link.md"), 404, "gone")
        self.assertEqual(self.api(self.endpoint + "?slug=wish", bearer=False).status,
                         self.api(self.state_url, bearer=False).status)


class WidgetMarkdownTest(unittest.TestCase):
    def test_every_task_the_page_shows_is_counted(self):
        source = ("# Shopping\n\n    - [ ] Milk\n    - [x] Bread\n\n- [ ] Eggs\n\n  more about them\n\nSee[^1]\n\n"
                  "[^1]: - [ ] Flour\n")
        page = str(web_md.render(source))
        items = web_md.widget_summary(source)["items"]
        self.assertEqual([i["text"] for i in items], ["Milk", "Bread", "Eggs", "Flour"])
        self.assertEqual(len(items), page.count('class="task"') + page.count('class="task done"'))

    def test_tasks_at_all_list_levels_skip_fenced_code(self):
        source = """---
- [ ] Metadata
---
# Shopping

```markdown
- [ ] Fenced
```
1. [ ] **Milk**
   - [x] `Bread`
     + [ ] [Butter](https://example.com)
       1) [X] Flour
   - ~~~md
     * [ ] Fenced too
     ~~~
   - [ ] Eggs
* [ ] [Beans][beans]
> ~~~
> - [ ] Quoted code
> ~~~

[beans]: https://example.com
"""
        self.assertEqual(web_md.widget_summary(source), {"items": [
            {"text": label, "done": done} for label, done in
            [("Milk", False), ("Bread", True), ("Butter", False), ("Flour", True), ("Eggs", False), ("Beans", False)]
        ]})

    def test_footnote_markers_supply_task_text_only_when_needed(self):
        source = "- [ ] [^note]\n- [x] Milk[^note]\n- [ ] \n\n[^note]: A note.\n"
        self.assertEqual(web_md.render(source).count('class="task-item"'), 3)
        self.assertEqual(web_md.widget_summary(source), {"items": [
            {"text": "[1]", "done": False},
            {"text": "Milk", "done": True},
        ]})

    def test_first_paragraph_skips_other_blocks_and_ends_on_a_word(self):
        source = ("---\nname: Shopping\n---\n# Shopping\n\n"
                  "| A | B |\n| --- | --- |\n| Milk | Bread |\n\n"
                  "```text\nMilk\n```\n\n- A list\n\n> A quote\n\n"
                  "**Milk** and [bread](https://example.com)\nare here. " + "more " * 70 + "\n\nLast.")
        expected = ("Milk and bread are here. " + "more " * 55).strip()
        self.assertEqual(web_md.widget_summary(source), {"text": expected})

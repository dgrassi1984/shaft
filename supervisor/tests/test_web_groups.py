"""Web sidebar rendering and POST routes for custom thread groups."""
import re
import threading
import unittest
from unittest import mock
from urllib.parse import urlencode

from supervisor import messages, reminder_threads, thread_groups, web, web_chat, web_pages
from supervisor.tests import test_web_chat


class WebGroupsTest(test_web_chat.ChatRoutesCase):
    def setUp(self):
        super().setUp()
        self.history = []
        p_msg = mock.patch.object(messages, "shared", side_effect=lambda: self.history)
        p_msg.start()
        self.addCleanup(p_msg.stop)

    def html(self, path):
        response = self.req(path, cookie=self.cookie)
        self.assertEqual(response.status, 200, response.body[:200])
        return response.body.decode()

    def post(self, path, fields=None):
        body = urlencode(fields or {}).encode() if fields is not None else b""
        return self.req(path, "POST", cookie=self.cookie,
                        headers={"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie),
                                 "content-type": "application/x-www-form-urlencoded"},
                        body=body)

    def _thread(self, cid, title, *, pinned=False, movable=True, group_id=None, event=None, kind=None):
        row = {"id": cid, "title": title, "state": "idle", "waiting": None, "failed": False,
               "pinned": pinned, "movable": movable, "updated": "2026-12-01T10:00:00",
               "created": "2026-12-01T09:00:00", "last": "2026-12-01T10:00:00", "group_id": group_id}
        if event is not None:
            row["event"] = event
        if kind is not None:
            row["kind"] = kind
        return row

    def test_without_groups_html_is_flat_and_unchanged(self):
        threads = [
            self._thread("c1", "Pinned one", pinned=True, movable=False),
            self._thread("c2", "Ordinary topic", pinned=False, movable=True),
        ]
        with mock.patch("supervisor.web_seen.unread_conversations", return_value={}):
            without_arg = str(web_pages.thread_rows("wisp", threads, ""))
            with_empty = str(web_pages.thread_rows("wisp", threads, "", groups=[]))
        self.assertEqual(without_arg, with_empty)
        self.assertNotIn("railgroup", without_arg)
        self.assertNotIn("railsection", without_arg)
        self.assertNotIn("data-group-id", without_arg)
        self.assertNotIn("data-order-ids", without_arg)
        self.assertNotIn('data-focus="thread-', without_arg)
        self.assertIn('data-focus="grip-wisp/c2"', without_arg)
        self.assertIn('data-focus="menu-wisp/c1"', without_arg)

        # No threads and no groups: still no disclosure or railthreads container
        rail = self.html("/fragment/rail?c=i:wisp&t=from")
        self.assertNotIn("data-disclose=", rail)
        self.assertNotIn('class="railthreads"', rail)

    def test_groups_order_duplicates_and_unique_focus_keys(self):
        ev = {"start": "2026-12-10T10:00:00+00:00", "end": "2026-12-10T11:00:00+00:00"}
        threads = [
            self._thread("c-pin-g", "Pinned in group", pinned=True, movable=False, group_id="grp-a", kind="topic"),
            self._thread("c-pin-only", "Pinned solo", pinned=True, movable=False, group_id=None, kind="topic"),
            self._thread("c-topic-g", "Topic in A", pinned=False, movable=True, group_id="grp-a", kind="topic"),
            self._thread("c-meet-g", "Meeting in A", pinned=False, movable=True, group_id="grp-a", event=ev, kind="meeting"),
            self._thread("c-rem-g", "Reminder in B", pinned=False, movable=True, group_id="grp-b", kind="reminder"),
            self._thread("c-rest", "Ungrouped topic", pinned=False, movable=True, group_id=None, kind="topic"),
        ]
        groups = [{"id": "grp-a", "name": "Alpha <1>"}, {"id": "grp-b", "name": "Beta"}]
        with mock.patch("supervisor.web_seen.unread_conversations", return_value={}):
            rendered = str(web_pages.thread_rows("wisp", threads, "", on="c-pin-g", hand=True, groups=groups))

        # Section order: pinned -> grp-a -> grp-b -> rest
        idx_pin = rendered.index('class="railsection railsection-pinned"')
        idx_a = rendered.index('class="railgroup" data-group-id="grp-a"')
        idx_b = rendered.index('class="railgroup" data-group-id="grp-b"')
        idx_rest = rendered.index('class="railsection railsection-rest"')
        self.assertTrue(idx_pin < idx_a < idx_b < idx_rest)

        sec_pin = rendered[idx_pin:idx_a]
        sec_a = rendered[idx_a:idx_b]
        sec_b = rendered[idx_b:idx_rest]
        sec_rest = rendered[idx_rest:]
        self.assertIn("Other threads", sec_rest)

        # Pinned: both pinned threads, in order
        self.assertEqual(re.findall(r'data-order-id="([^"]+)"', sec_pin), ["c-pin-g", "c-pin-only"])
        # Group A: pinned + topic + meeting, in server's relative order; name escaped
        self.assertIn("Alpha &lt;1&gt;", sec_a)
        self.assertEqual(re.findall(r'data-order-id="([^"]+)"', sec_a), ["c-pin-g", "c-topic-g", "c-meet-g"])
        # Group B: reminder
        self.assertEqual(re.findall(r'data-order-id="([^"]+)"', sec_b), ["c-rem-g"])
        # Remaining: meeting + reminder (duplicated!) + ungrouped topic; NOT ordinary topic in group or pinned
        self.assertEqual(re.findall(r'data-order-id="([^"]+)"', sec_rest), ["c-meet-g", "c-rem-g", "c-rest"])
        self.assertNotIn("c-topic-g", sec_rest)
        self.assertNotIn("c-pin-g", sec_rest)

        # Global movable order preserved for hand-order `after` calculation
        self.assertIn('data-order-ids="[&quot;c-topic-g&quot;,&quot;c-meet-g&quot;,&quot;c-rem-g&quot;,&quot;c-rest&quot;]"', rendered)

        # Current thread marked in both places (pinned and group A)
        self.assertEqual(rendered.count('aria-current="page"'), 2)

        # Every data-focus key is unique across the entire fragment despite duplicates
        focus_keys = re.findall(r'data-focus="([^"]+)"', rendered)
        self.assertEqual(len(focus_keys), len(set(focus_keys)))

    def test_group_unread_counts_threads_and_hides_zero(self):
        threads = [
            self._thread("c1", "One", group_id="grp-a", kind="topic"),
            self._thread("c2", "Two", group_id="grp-a", kind="topic"),
            self._thread("c3", "Three", group_id="grp-a", kind="topic"),
            self._thread("c4", "Four", group_id="grp-b", kind="reminder"),
            self._thread("c5", "Five", group_id="grp-c", kind="topic"),
        ]
        groups = [
            {"id": "grp-a", "name": "Two unread"},
            {"id": "grp-b", "name": "One unread"},
            {"id": "grp-c", "name": "None unread"},
        ]
        unread = {"c1": True, "c2": True, "c3": False, "c4": True, "c5": False, "from": False}
        with mock.patch("supervisor.web_seen.unread_conversations", return_value=unread):
            rail = str(web_pages.rail(["wisp"], "i:wisp", chats={"wisp": {"threads": threads, "groups": groups}}))

        # Instance total counts each unread thread once (c1, c2, c4 = 3, even though c4 is a reminder shown twice)
        self.assertIn('data-unread-threads="3"', rail)

        idx_a = rail.index('class="railgroup" data-group-id="grp-a"')
        idx_b = rail.index('class="railgroup" data-group-id="grp-b"')
        idx_c = rail.index('class="railgroup" data-group-id="grp-c"')
        sec_a = rail[idx_a:idx_b]
        sec_b = rail[idx_b:idx_c]
        sec_c = rail[idx_c:rail.index('class="railsection railsection-rest"')]

        self.assertIn('<span class="railgroup-count" aria-hidden="true">2</span><span class="sr">, 2 unread threads</span>', sec_a)
        self.assertIn('<span class="railgroup-count" aria-hidden="true">1</span><span class="sr">, 1 unread thread</span>', sec_b)
        self.assertNotIn("railgroup-count", sec_c)
        self.assertNotIn("unread thread", sec_c)

    def test_empty_group_renders_header_and_new_thread_form(self):
        g = thread_groups.create("wisp", 'Business & "plan"')
        rail = self.html("/fragment/rail?c=i:wisp&t=from")
        self.assertIn('data-disclose="wisp"', rail)
        self.assertIn(f'data-group-id="{g["id"]}"', rail)
        self.assertIn('aria-expanded="true"', rail)
        self.assertIn(f'aria-controls="group-wisp-{g["id"]}"', rail)
        self.assertIn("Business &amp; &quot;plan&quot;", rail)
        self.assertIn(f'<input type="hidden" name="group_id" value="{g["id"]}">', rail)
        self.assertIn('data-post="/chat/wisp/new" data-after="open-thread"', rail)
        self.assertIn("data-group-menu", rail)
        self.assertIn(f'id="group-wisp-{g["id"]}" data-group-id="{g["id"]}"></div>', rail)

    def test_rail_fragment_resolves_reminder_and_meeting_kinds_and_updates_etag(self):
        c_topic = self.chat_with([])
        c_topic["title"] = "Topic"
        web_chat.save(c_topic)
        c_rem = self.chat_with([])
        c_rem["title"] = "Reminder"
        web_chat.save(c_rem)
        g = thread_groups.create("wisp", "Focus")
        thread_groups.assign("wisp", c_topic["id"], g["id"])
        thread_groups.assign("wisp", c_rem["id"], g["id"])

        with mock.patch.object(reminder_threads, "thread_ids", return_value={c_rem["id"]}):
            r1 = self.req("/fragment/rail?c=i:wisp&t=from", cookie=self.cookie)
            self.assertEqual(r1.status, 200)
            body = r1.body.decode()
            idx_g = body.index(f'class="railgroup" data-group-id="{g["id"]}"')
            idx_rest = body.index('class="railsection railsection-rest"')
            self.assertIn(c_topic["id"], body[idx_g:idx_rest])
            self.assertIn(c_rem["id"], body[idx_g:idx_rest])
            self.assertNotIn(c_topic["id"], body[idx_rest:])
            self.assertIn(c_rem["id"], body[idx_rest:])

            # Renaming the group changes the rail's ETag
            thread_groups.rename("wisp", g["id"], "Focused")
            r2 = self.req("/fragment/rail?c=i:wisp&t=from", cookie=self.cookie,
                          headers={"if-none-match": r1.headers["ETag"]})
            self.assertEqual(r2.status, 200)
            self.assertNotEqual(r1.headers["ETag"], r2.headers["ETag"])
            self.assertIn("Focused", r2.body.decode())

    def test_post_group_routes_success(self):
        c = self.chat_with([])

        # create without cid
        r = self.post("/chat/wisp/groups/create", {"name": "Alpha"})
        self.assertEqual(r.status, 200)
        g1 = re.search(r'data-group-id="([^"]+)"', r.body.decode())[1]
        self.assertEqual([g["name"] for g in thread_groups.groups("wisp")], ["Alpha"])

        # create with cid assigns in the same write
        r = self.post("/chat/wisp/groups/create", {"name": "Beta", "cid": c["id"]})
        self.assertEqual(r.status, 200)
        g2 = re.search(r'data-group-id="([^"]+)"', r.body.decode())[1]
        self.assertEqual(thread_groups.of("wisp").get(c["id"]), g2)

        # rename
        r = self.post("/chat/wisp/groups/rename", {"id": g1, "name": "Alpha Prime"})
        self.assertEqual(r.status, 200)
        self.assertEqual([g["name"] for g in thread_groups.groups("wisp")], ["Alpha Prime", "Beta"])

        # move to first (empty after -> None)
        r = self.post("/chat/wisp/groups/move", {"id": g2, "after": ""})
        self.assertEqual(r.status, 200)
        self.assertEqual([g["id"] for g in thread_groups.groups("wisp")], [g2, g1])

        # move after g1
        r = self.post("/chat/wisp/groups/move", {"id": g2, "after": g1})
        self.assertEqual(r.status, 200)
        self.assertEqual([g["id"] for g in thread_groups.groups("wisp")], [g1, g2])

        # assign to g1, then remove (empty group_id -> None)
        r = self.post("/chat/wisp/groups/assign", {"cid": c["id"], "group_id": g1})
        self.assertEqual(r.status, 200)
        self.assertEqual(thread_groups.of("wisp").get(c["id"]), g1)
        r = self.post("/chat/wisp/groups/assign", {"cid": c["id"], "group_id": ""})
        self.assertEqual(r.status, 200)
        self.assertNotIn(c["id"], thread_groups.of("wisp"))

        # delete
        r = self.post("/chat/wisp/groups/delete", {"id": g2})
        self.assertEqual(r.status, 200)
        self.assertEqual([g["id"] for g in thread_groups.groups("wisp")], [g1])

    def test_post_group_routes_400_404_409(self):
        c = self.chat_with([])
        g = thread_groups.create("wisp", "Alpha")
        other = thread_groups.create("wisp", "Beta", cid=c["id"])
        before = thread_groups.rev("wisp")

        # 400 malformed / missing required fields
        for path, fields in [
            ("/chat/wisp/groups/create", {}),
            ("/chat/wisp/groups/rename", {"id": g["id"]}),
            ("/chat/wisp/groups/rename", {"name": "New"}),
            ("/chat/wisp/groups/move", {}),
            ("/chat/wisp/groups/move", {"id": other["id"]}),
            ("/chat/wisp/groups/delete", {}),
            ("/chat/wisp/groups/assign", {"group_id": g["id"]}),
            ("/chat/wisp/groups/assign", {"cid": c["id"]}),
        ]:
            r = self.post(path, fields)
            self.assertEqual(r.status, 400, (path, fields, r.body))
        self.assertEqual(thread_groups.rev("wisp"), before)
        self.assertEqual(thread_groups.groups("wisp"), [g, other])
        self.assertEqual(thread_groups.of("wisp"), {c["id"]: other["id"]})

        # 404 unknown instance, unknown op, or thread_groups.Missing
        self.assertEqual(self.post("/chat/nope/groups/create", {"name": "X"}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/unknown", {"name": "X"}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/rename", {"id": "grp-missing", "name": "Y"}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/move", {"id": "grp-missing", "after": ""}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/delete", {"id": "grp-missing"}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/assign", {"cid": "web-missing", "group_id": g["id"]}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/create", {"name": "Z", "cid": "from"}).status, 404)

        # 409 thread_groups.Refused (duplicate, reserved, blank, deleted destination/after)
        for path, fields in [
            ("/chat/wisp/groups/create", {"name": "alpha"}),
            ("/chat/wisp/groups/create", {"name": "Pinned"}),
            ("/chat/wisp/groups/create", {"name": "   "}),
            ("/chat/wisp/groups/rename", {"id": g["id"], "name": "Main"}),
            ("/chat/wisp/groups/move", {"id": g["id"], "after": "grp-gone"}),
            ("/chat/wisp/groups/assign", {"cid": c["id"], "group_id": "grp-gone"}),
        ]:
            r = self.post(path, fields)
            self.assertEqual(r.status, 409, (path, fields, r.body))
            self.assertIn(b"<p>", r.body)

    def test_post_chat_new_with_group_id_and_refusal(self):
        g = thread_groups.create("wisp", "Focus")
        r = self.post("/chat/wisp/new", {"group_id": g["id"]})
        self.assertEqual(r.status, 200)
        cid = re.search(r'data-cid="([^"]+)"', r.body.decode())[1]
        self.assertEqual(thread_groups.of("wisp").get(cid), g["id"])

        # Empty group_id creates an ungrouped thread
        r = self.post("/chat/wisp/new", {"group_id": ""})
        self.assertEqual(r.status, 200)
        cid2 = re.search(r'data-cid="([^"]+)"', r.body.decode())[1]
        self.assertNotIn(cid2, thread_groups.of("wisp"))

        # Deleted group -> 409 and no thread is created
        before = len(web_chat.threads("wisp"))
        r = self.post("/chat/wisp/new", {"group_id": "grp-gone"})
        self.assertEqual(r.status, 409)
        self.assertIn(b"no longer exists", r.body)
        self.assertEqual(len(web_chat.threads("wisp")), before)

    def test_lists_do_not_wait_for_a_thread_being_ended(self):
        """Ending a thread holds the instance's lock while the API answers (up to 15 s): the sidebar is read meanwhile."""
        c = self.chat_with([])
        group = thread_groups.create("wisp", "Alpha", cid=c["id"])
        got = []
        with web_chat._inst_lock("wisp"), mock.patch.object(web_chat, "summary", return_value={}):
            reader = threading.Thread(target=lambda: got.append(web._rail_chats(["wisp"])["wisp"]), daemon=True)
            reader.start()
            reader.join(5)
            self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["groups"], [group])
        self.assertEqual(got[0]["threads"][0]["group_id"], group["id"])


if __name__ == "__main__":
    unittest.main()

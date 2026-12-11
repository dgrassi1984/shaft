"""Sidebar order: instances by hand (concurrent device moves), threads pinned first then by last update or by hand."""
import html
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, web_chat
from supervisor.tests import test_app_api as app_tests


class OrderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sup = Path(tmp.name)
        for target in (core, web_chat):
            patch = mock.patch.object(target, "SUP_DIR", self.sup)
            patch.start()
            self.addCleanup(patch.stop)

    def thread(self, cid, created, **extra):
        chat = {"id": cid, "instance": "wisp", "created": created, "state": "idle", "turns": [], "reply": None, **extra}
        web_chat.save(chat)
        return chat

    def test_unpinned_threads_follow_their_last_update_newest_first(self):
        """2026-12-03: threads were hand-ordered (a reply never moved one); the operator asked for the rest by last
        update, the thread just written in on top."""
        a = self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        self.thread("web-c", "2026-01-03")
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-c", "web-b", "web-a"])
        a["turns"] = [dict(role="user", content="hello", ts="2026-01-04")]   # the operator's own message moves it too
        web_chat.save(a)
        rows = web_chat.threads("wisp")
        self.assertEqual([c["id"] for c in rows], ["web-a", "web-c", "web-b"])
        self.assertEqual([c["updated"] for c in rows], ["2026-01-04", "2026-01-03", "2026-01-02"])
        self.assertEqual({c["pinned"] for c in rows}, {False})

    def test_a_message_routed_to_a_thread_moves_it(self):
        """A cycle's answer written into a thread is no turn of it: it still counts as the thread's last update."""
        from supervisor import messages
        self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        row = {"file": "f", "from": "wisp", "to": "operator", "ts": "2026-01-05", "kind": "note", "text": "x",
               "thread": "web-a"}
        with mock.patch.object(messages, "history", return_value=[{**row, "read": True}]):
            self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-a", "web-b"])

    def test_a_legacy_message_moves_no_thread(self):
        """Review 2026-12-03: a message with neither talk nor thread falls in every thread whose time span holds it;
        counting it gave every such thread its time, and the creation tiebreak reordered them."""
        from supervisor import messages
        a = self.thread("web-a", "2026-01-01", turns=[{"role": "user", "content": "x", "ts": "2026-01-05"}])
        self.thread("web-b", "2026-01-02")
        row = {"file": "f", "from": "wisp", "to": "operator", "ts": "2026-01-09", "kind": "note", "text": "x",
               "read": True}
        with mock.patch.object(messages, "history", return_value=[row]):
            rows = web_chat.threads("wisp")
        self.assertEqual([(c["id"], c["updated"]) for c in rows], [("web-a", "2026-01-05"), ("web-b", "2026-01-02")])
        self.assertEqual(a["id"], "web-a")

    def test_pinned_threads_come_first_last_pinned_on_top_whatever_moves_below(self):
        from supervisor import order
        a = self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        self.thread("web-c", "2026-01-03")
        self.thread("web-d", "2026-01-04")
        self.assertEqual(order.set_thread_pin("wisp", "web-a", True), {"rev": 1, "ids": ["web-a"]})
        self.assertEqual(order.set_thread_pin("wisp", "web-b", True), {"rev": 2, "ids": ["web-b", "web-a"]})
        self.assertEqual(order.set_thread_pin("wisp", "web-a", True), {"rev": 2, "ids": ["web-b", "web-a"]})
        rows = web_chat.threads("wisp")
        self.assertEqual([(c["id"], c["pinned"]) for c in rows],
                         [("web-b", True), ("web-a", True), ("web-d", False), ("web-c", False)])
        a["turns"] = [dict(role="assistant", content="reply", ts="2026-01-09")]    # activity never reorders the pins
        web_chat.save(a)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-b", "web-a", "web-d", "web-c"])
        self.assertEqual(order.set_thread_pin("wisp", "web-b", False), {"rev": 3, "ids": ["web-a"]})
        self.assertEqual(order.set_thread_pin("wisp", "web-b", False), {"rev": 3, "ids": ["web-a"]})
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-a", "web-d", "web-c", "web-b"])
        self.assertEqual(json.loads((self.sup / "web/thread-pins/wisp.json").read_text()), {"rev": 3, "ids": ["web-a"]})
        self.assertEqual((self.sup / "web/thread-pins/wisp.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(order.thread_pins_rev("wisp"), 3)

    def test_a_thread_moved_by_hand_keeps_its_place_and_new_threads_come_on_top(self):
        """2026-12-04: the operator drags the unpinned threads. The first move keeps the others where they were on
        screen; from then on activity moves no thread, new ones come on top, and Sort by Last Update goes back."""
        from supervisor import order
        a = self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        self.thread("web-c", "2026-01-03")
        self.assertFalse(order.hand_ordered("wisp"))
        self.assertEqual(order.move_thread("wisp", "web-a", None), {"rev": 1, "ids": ["web-a", "web-c", "web-b"]})
        self.assertTrue(order.hand_ordered("wisp"))
        self.assertEqual(order.move_thread("wisp", "web-c", "web-b"), {"rev": 2, "ids": ["web-a", "web-b", "web-c"]})
        self.assertEqual(order.move_thread("wisp", "web-c", "web-b")["rev"], 2)        # the same move writes nothing
        a["turns"] = [dict(role="assistant", content="reply", ts="2026-01-09")]
        web_chat.save(a)
        web_chat.save({**web_chat.load("web-b"), "turns": [dict(role="user", content="x", ts="2026-01-10")]})
        self.thread("web-d", "2026-01-04")
        self.thread("web-e", "2026-01-05")
        rows = web_chat.threads("wisp")
        self.assertEqual([c["id"] for c in rows], ["web-e", "web-d", "web-a", "web-b", "web-c"])
        self.assertEqual({c["movable"] for c in rows}, {True})
        order.set_thread_pin("wisp", "web-b", True)                                      # a pin leaves the hand order
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-b", "web-e", "web-d", "web-a", "web-c"])
        with self.assertRaises(order.Refused):
            order.move_thread("wisp", "web-b", None)
        with self.assertRaises(order.Missing):
            order.move_thread("wisp", "web-z", None)
        with self.assertRaises(order.Refused):
            order.move_thread("wisp", "web-a", "web-z")
        order.set_thread_pin("wisp", "web-b", False)                                     # back to its place
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-e", "web-d", "web-a", "web-b", "web-c"])
        self.assertEqual(order.sort_threads_by_update("wisp"), {"rev": 3, "ids": []})
        self.assertFalse(order.hand_ordered("wisp"))
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-b", "web-a", "web-e", "web-d", "web-c"])
        self.assertEqual((self.sup / "web/thread-order/wisp.json").stat().st_mode & 0o777, 0o600)

    def test_a_move_in_place_keeps_the_order_by_last_update_and_a_pinned_thread_keeps_its_place(self):
        """Review 2026-12-04: ⌥⌘↑ on the top thread switched the instance to hand order without moving anything; a move
        made while a thread was pinned forgot that thread's place; a thread moved below itself was a 500."""
        from supervisor import order
        self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        self.thread("web-c", "2026-01-03")
        self.assertEqual(order.move_thread("wisp", "web-c", None), {"rev": 0, "ids": []})     # on top already
        self.assertEqual(order.move_thread("wisp", "web-b", "web-c"), {"rev": 0, "ids": []})  # below c already
        self.assertFalse(order.hand_ordered("wisp"))
        self.assertEqual(order.move_thread("wisp", "web-c", "web-c"), {"rev": 0, "ids": []})
        order.move_thread("wisp", "web-c", "web-a")                                           # b, a, c
        order.set_thread_pin("wisp", "web-a", True)
        order.move_thread("wisp", "web-c", None)                                              # c, b (a pinned)
        self.assertEqual(order.move_thread("wisp", "web-c", "web-c")["ids"], ["web-c", "web-b", "web-a"])
        order.set_thread_pin("wisp", "web-a", False)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-c", "web-b", "web-a"])

    def test_upcoming_event_threads_are_not_moved_by_hand(self):
        from supervisor import order
        self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        rows = order.threads("wisp", [web_chat.load("web-a"), web_chat.load("web-b")], {},
                             {"web-a": {"start": "2999-01-01T10:00:00+00:00", "end": "2999-01-01T11:00:00+00:00"}})
        self.assertEqual([(c["id"], c["movable"]) for c in rows], [("web-a", False), ("web-b", True)])

    def test_only_open_threads_pin_and_closed_ones_leave_the_pins(self):
        from supervisor import order
        a = self.thread("web-a", "2026-01-01")
        self.thread("web-b", "2026-01-02")
        self.thread("web-x", "2026-01-02", state="ended")
        order.set_thread_pin("wisp", "web-a", True)
        for cid in ("web-x", "web-missing"):
            with self.assertRaises(order.Missing):
                order.set_thread_pin("wisp", cid, True)
        for cid in ("from", "current", ""):
            with self.assertRaises(order.Refused):
                order.set_thread_pin("wisp", cid, True)
        a["state"] = "ended"
        web_chat.save(a)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-b"])
        self.assertEqual(order.set_thread_pin("wisp", "web-b", True), {"rev": 2, "ids": ["web-b"]})

    def test_invalid_instance_names_cannot_escape_the_pins_directory(self):
        from supervisor import order
        for name in ("../example", "/example", "Example", ""):
            with self.assertRaises(order.Refused):
                order.threads(name, [], {})
            with self.assertRaises(order.Refused):
                order.set_thread_pin(name, "web-a", True)
            with self.assertRaises(order.Refused):
                order.thread_pins_rev(name)

    def test_instance_first_sight_persists_baseline_and_appends_without_rewriting_reads(self):
        from supervisor import order
        self.assertEqual(order.instances(["example-b", "example-c"]), ["example-b", "example-c"])
        self.assertEqual(order.instances(["example-a", "example-c", "example-b"]),
                         ["example-b", "example-c", "example-a"])
        self.assertEqual(order.instances(["example-d", "example-a", "example-b", "example-c"]),
                         ["example-b", "example-c", "example-a", "example-d"])
        saved = json.loads((self.sup / "web/instance-order.json").read_text())
        self.assertEqual(saved, {"rev": 2, "ids": ["example-b", "example-c", "example-a", "example-d"]})
        with mock.patch.object(order, "_write", side_effect=AssertionError("unchanged reads must not write")):
            self.assertEqual(order.instances(["example-c", "example-b"]), ["example-b", "example-c"])

    def test_instance_order_new_names_last_and_move_semantics(self):
        from supervisor import order, web
        with mock.patch.object(core, "instance_names", return_value=["wisp", "kiln"]):
            self.assertEqual(web._names(), ["wisp", "kiln"])
            self.assertEqual(order.move_instance("kiln", None), {"rev": 1, "ids": ["kiln", "wisp"]})
            self.assertEqual(web._names(), ["kiln", "wisp"])
            self.assertEqual(order.move_instance("kiln", "kiln"), {"rev": 1, "ids": ["kiln", "wisp"]})
            self.assertEqual(order.move_instance("kiln", "wisp"), {"rev": 2, "ids": ["wisp", "kiln"]})
            self.assertEqual(order.move_instance("kiln", "missing"), {"rev": 3, "ids": ["kiln", "wisp"]})
            with self.assertRaises(order.Refused):
                order.move_instance("missing", None)
        self.assertEqual(order.instances(["wisp", "example"]), ["wisp", "example"])
        self.assertEqual(order.instances(["wisp", "kiln", "example"]), ["kiln", "wisp", "example"])
        self.assertEqual(order.instance_rev(), 4)
        self.assertEqual((self.sup / "web/instance-order.json").stat().st_mode & 0o777, 0o600)


class OrderRoutesTest(app_tests.AppTest):
    def test_deleting_a_pinned_artifact_forgets_only_its_pin(self):
        for slug in ("first", "second"):
            folder = self.inst / "wisp/notes/artifacts" / slug
            folder.mkdir(parents=True)
            (folder / "index.html").write_text(f"<title>{slug}</title>")
            self.get("/app/v1/artifacts/wisp/pin", method="POST", data={"slug": slug})
        deleted = self.get("/app/v1/artifacts/wisp/delete", method="POST", data={"slug": "second"})
        self.assertEqual([pin["slug"] for pin in deleted["pins"]], ["first"])
        folder.mkdir()
        (folder / "index.html").write_text("<title>Recreated</title>")
        self.assertEqual([pin["slug"] for pin in self.get("/app/v1/instances")["pins"]], ["first"])
        listed = self.get("/app/v1/artifacts/wisp")["artifacts"]
        self.assertEqual({a["slug"]: a["pinned"] for a in listed}, {"first": True, "second": False})

    def test_web_pin_and_instance_move_have_auth_and_csrf(self):
        from supervisor import order
        self.chat([], cid="web-a")
        self.chat([], cid="web-b", created="2026-11-04")
        cookie = self.paired()
        routes = [("/chat/wisp/pin", b"cid=web-a&pinned=1"), ("/instances/move", b"name=wisp&after=")]
        headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie),
                   "content-type": "application/x-www-form-urlencoded"}
        for path, body in [("/chat/wisp/unqueue", b"mid=x"), *routes]:
            for bad_headers in ({}, {"sec-fetch-site": "same-origin"},
                                {**headers, "sec-fetch-site": "cross-site", "origin": "https://example.com"}):
                self.assertEqual(self.req(path, "POST", cookie=cookie, body=body, headers=bad_headers).status, 403)
            self.assertEqual(self.req(path, "POST", body=body, headers=headers).status, 403)
        r = self.req("/chat/wisp/pin", "POST", cookie=cookie, body=b"cid=web-a&pinned=1", headers=headers)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-a", "web-b"])
        rail = self.req("/fragment/rail?c=i:wisp", cookie=cookie).body.decode()
        self.assertRegex(rail, r'class="railrow threadrow pinned" data-order-id="web-a"[^>]*data-pinned="1"')
        self.assertNotIn('data-focus="grip-wisp/web-a"', rail)       # a pinned thread is not moved by hand
        self.assertIn('data-focus="grip-wisp/web-b"', rail)          # the others are (2026-12-04)
        self.assertIn('data-hand="0"', rail)
        self.assertIn('data-focus="grip-wisp"', rail)                # instances keep theirs
        r = self.req("/chat/wisp/pin", "POST", cookie=cookie, body=b"cid=web-a&pinned=0", headers=headers)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(order.thread_pins_rev("wisp"), 2)
        r = self.req("/instances/move", "POST", cookie=cookie, body=b"name=wisp&after=", headers=headers)
        self.assertEqual(r.status, 200, r.body)
        self.assertIn(b'data-rev="1"', r.body)
        stored = re.search(r'data-ids="([^"]*)"', r.body.decode())[1]
        self.assertEqual(json.loads(html.unescape(stored)), ["wisp"])
        self.assertEqual(self.req("/chat/wisp/pin", "POST", cookie=cookie, body=b"cid=from", headers=headers).status, 400)
        self.assertEqual(self.req("/chat/wisp/pin", "POST", cookie=cookie, body=b"cid=web-z", headers=headers).status, 404)
        self.assertEqual(self.req("/chat/wisp/move", "POST", cookie=cookie, body=b"id=web-z", headers=headers).status, 404)
        r = self.req("/chat/wisp/move", "POST", cookie=cookie, body=b"id=web-b&after=web-a", headers=headers)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual([c["id"] for c in web_chat.threads("wisp")], ["web-a", "web-b"])
        self.assertIn('data-hand="1"', self.req("/fragment/rail?c=i:wisp", cookie=cookie).body.decode())
        self.assertEqual(self.req("/chat/wisp/sort", "POST", cookie=cookie, body=b"cid=web-a", headers=headers).status, 200)
        self.assertFalse(order.hand_ordered("wisp"))
        for path in ("/chat/wisp/move", "/chat/wisp/sort"):
            self.assertEqual(self.req(path, "POST", body=b"id=web-a", headers=headers).status, 403)
            self.assertEqual(self.req(path, "POST", cookie=cookie, body=b"id=web-a", headers={}).status, 403)
        self.assertEqual(self.req("/instances/move", "POST", cookie=cookie, body=b"name=missing", headers=headers).status, 409)

    def test_app_pins_answer_the_threads_refuse_unknown_and_require_bearer(self):
        self.chat([], cid="web-a")
        self.chat([], cid="web-b", created="2026-11-04")
        listed = self.get("/app/v1/threads/wisp/pin", method="POST", data={"id": "web-a", "pinned": True})
        self.assertEqual([(t["id"], t["pinned"]) for t in listed["threads"]], [("web-a", True), ("web-b", False)])
        self.assertEqual(listed, self.get("/app/v1/threads/wisp"))
        self.assertIn("updated", listed["threads"][0])
        listed = self.get("/app/v1/threads/wisp/pin", method="POST", data={"id": "web-a", "pinned": False})
        self.assertEqual([(t["id"], t["pinned"]) for t in listed["threads"]], [("web-b", False), ("web-a", False)])
        self.assertEqual(self.get("/app/v1/instances/move", method="POST", data={"name": "wisp", "after": None}),
                         {"rev": 1, "ids": ["wisp"]})
        self.chat([], cid="web-ended", state="ended")
        web_chat.save({**web_chat.load("web-a"), "id": "web-foreign", "instance": "kiln"})
        for cid in ("web-unknown", "web-ended", "web-foreign"):
            self.error(self.api("/app/v1/threads/wisp/pin", "POST", {"id": cid}), 404, "not_found")
        self.error(self.api("/app/v1/threads/wisp/pin", "POST", {"id": "from"}), 400, "bad_request")
        self.error(self.api("/app/v1/threads/wisp/pin", "POST", {"id": "web-a", "pinned": "yes"}), 400, "bad_request")
        self.error(self.api("/app/v1/instances/move", "POST", {"name": "missing"}), 409, "refused")
        self.error(self.api("/app/v1/threads/wisp/move", "POST", {"id": "web-unknown"}), 404, "not_found")
        for path in ("/app/v1/threads/wisp/pin", "/app/v1/threads/wisp/move", "/app/v1/threads/wisp/sort",
                     "/app/v1/instances/move"):
            self.error(self.req(path, "POST"), 401, "unpaired")

    def test_app_move_and_sort_answer_the_threads(self):
        """2026-12-04: the unpinned threads are moved by hand again; Sort by Last Update forgets the hand order."""
        self.chat([], cid="web-a")
        self.chat([], cid="web-b", created="2026-11-04")
        self.chat([], cid="web-c", created="2026-11-05")
        listed = self.get("/app/v1/threads/wisp")
        self.assertEqual(listed["order"], "updated")
        self.assertEqual([(t["id"], t["movable"]) for t in listed["threads"]],
                         [("web-c", True), ("web-b", True), ("web-a", True)])
        listed = self.get("/app/v1/threads/wisp/move", method="POST", data={"id": "web-c", "after": "web-a"})
        self.assertEqual(listed["order"], "hand")
        self.assertEqual([t["id"] for t in listed["threads"]], ["web-b", "web-a", "web-c"])
        self.assertEqual(listed, self.get("/app/v1/threads/wisp"))
        self.get("/app/v1/threads/wisp/pin", method="POST", data={"id": "web-b", "pinned": True})
        self.error(self.api("/app/v1/threads/wisp/move", "POST", {"id": "web-b"}), 409, "refused")
        listed = self.get("/app/v1/threads/wisp/move", method="POST", data={"id": "web-c", "after": "web-b"})
        self.assertEqual([t["id"] for t in listed["threads"]], ["web-b", "web-c", "web-a"])   # below a pin: on top
        listed = self.get("/app/v1/threads/wisp/sort", method="POST", data={})
        self.assertEqual(listed["order"], "updated")
        self.assertEqual([t["id"] for t in listed["threads"]], ["web-b", "web-c", "web-a"])

    def test_threads_revision_changes_on_rename_order_create_close_and_state_only(self):
        from supervisor import order
        a = self.chat([], cid="web-a", title="A")
        self.chat([], cid="web-b", title="B", created="2026-11-04")

        def revision():
            threads = self.get("/app/v1/threads/wisp")
            rows = self.get("/app/v1/instances")
            rev = threads["threads_rev"]
            self.assertEqual(rows["instances"][0]["threads_rev"], rev)
            self.assertEqual(rows["instances_rev"], order.instance_rev())
            return rev

        rev = revision()
        self.assertEqual(revision(), rev)
        web_chat.rename("wisp", "web-a", "Renamed")
        renamed = revision()
        self.assertNotEqual(renamed, rev)
        order.set_thread_pin("wisp", "web-a", True)
        moved = revision()
        self.assertNotEqual(moved, renamed)
        a = web_chat.load("web-a")
        for state, reply in (("replying", {"started": "2026-11-04"}),
                             ("replying", {"started": "2026-11-04", "waiting": "waiting"}), ("idle", None)):
            a.update(state=state, reply=reply)
            web_chat.save(a)
            changed = revision()
            self.assertNotEqual(changed, moved)
            moved = changed
        a["turns"] = [app_tests.turn("assistant", "2026-11-05", "Answer")]
        web_chat.save(a)
        self.assertNotEqual(revision(), moved)  # a pinned thread's activity moves no row, but its time
        order.set_thread_pin("wisp", "web-a", False)
        moved = revision()
        b = web_chat.load("web-b")
        b["turns"] = [app_tests.turn("assistant", "2026-11-06", "Answer")]
        web_chat.save(b)
        self.assertNotEqual(revision(), moved)  # an unpinned thread's activity that reorders the rows refetches them
        moved = revision()
        b["turns"].append(app_tests.turn("assistant", "2026-11-07", "Again"))
        web_chat.save(b)
        # activity that leaves the order as it was still moves the row's time (review 2026-12-03: it went stale)
        self.assertNotEqual(revision(), moved)
        a["state"] = "ended"
        web_chat.save(a)
        closed = revision()
        self.assertNotEqual(closed, moved)
        web_chat.new_thread("wisp", "operator", "New")
        self.assertNotEqual(revision(), closed)

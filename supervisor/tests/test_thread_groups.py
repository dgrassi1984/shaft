"""Custom thread groups are shared sidebar metadata, independent of chat lifecycle and order."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, event_threads, order, thread_groups as groups, web_chat
from supervisor.tests import test_app_api as app


class ThreadGroupsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sup = Path(tmp.name)
        self.path = self.sup / "web/thread-groups/wisp.json"
        for target in (core, web_chat):
            patch = mock.patch.object(target, "SUP_DIR", self.sup)
            patch.start()
            self.addCleanup(patch.stop)

    def test_names_and_instance_scope(self):
        self.assertEqual((groups.groups("wisp"), groups.of("wisp"), groups.rev("wisp")), ([], {}, 0))
        self.assertFalse(self.path.exists())
        group = groups.create("wisp", "  Café\t  tasks\n ")
        self.assertEqual(group["name"], "Café tasks")
        self.assertRegex(group["id"], r"^grp-[0-9a-f]{16}$")
        for title in ("", " \n\t ", "x" * 61, "CAFE\u0301 TASKS", "café\n tasks",
                      "mAIN", "PINNED", "Topics", "MEETINGS", "reminders", "Older", "ARCHIVE",
                      "aRcHiVeD", " Archived\n THREADS "):
            with self.subTest(title=title), self.assertRaises(groups.Refused):
                groups.create("wisp", title)
        self.assertEqual(groups.rev("wisp"), 1)
        self.assertEqual(groups.create("kiln", "CAFÉ TASKS")["name"], "CAFÉ TASKS")
        other = groups.create("wisp", "x" * 60)
        with self.assertRaises(groups.Refused):
            groups.rename("wisp", other["id"], "café tasks")
        self.assertEqual(groups.groups("wisp"), [group, other])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_order_and_no_ops_write_nothing(self):
        a = groups.create("wisp", "Alpha")
        b = groups.create("wisp", "Beta")
        groups.move("wisp", b["id"], None)
        self.assertEqual(groups.groups("wisp"), [b, a])
        with mock.patch.object(groups, "_write", side_effect=AssertionError("no-op wrote")):
            groups.move("wisp", b["id"], b["id"])
            groups.move("wisp", a["id"], b["id"])
            groups.rename("wisp", b["id"], " Beta ")
            with self.assertRaises(groups.Refused):
                groups.move("wisp", a["id"], "gone")
            with self.assertRaises(groups.Missing):
                groups.rename("wisp", "gone", "New")
            with self.assertRaises(groups.Missing):
                groups.move("wisp", "gone", None)
            with self.assertRaises(groups.Missing):
                groups.delete("wisp", "gone")
        self.assertEqual(groups.rev("wisp"), 3)
        self.assertEqual(groups.groups("wisp"), [b, a])

    def test_invalid_unicode_names_leave_storage_readable_and_unchanged(self):
        group = groups.create("wisp", "Valid")
        before = self.path.read_bytes()
        for title in ("bad\ud800", "bad\x00", "bad\x1b", "bad\x7f", "bad\x9f"):
            with self.subTest(title=repr(title)):
                with self.assertRaises(groups.Refused):
                    groups.create("wisp", title)
                with self.assertRaises(groups.Refused):
                    groups.rename("wisp", group["id"], title)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(groups.groups("wisp"), [group])

    def test_hidden_event_threads_are_missing_but_visible_archives_can_be_assigned(self):
        quiet = web_chat.new_thread("wisp", "")["id"]
        closed = web_chat.new_thread("wisp", "")
        closed["state"] = "ended"
        web_chat.save(closed)
        archive = web_chat.new_thread("wisp", "")
        archive["state"] = "ended"
        web_chat.save(archive)
        with event_threads._locked("wisp") as state:
            state["events"] = {"quiet": {"cid": quiet, "hidden": True},
                               "closed": {"cid": closed["id"], "hidden": True, "closed": True}}
        self.assertEqual([c["id"] for c in web_chat.chats("wisp")], [archive["id"]])
        group = groups.create("wisp", "Valid")
        before = self.path.read_bytes()
        for cid in (quiet, closed["id"]):
            with self.assertRaises(groups.Missing):
                groups.assign("wisp", cid, group["id"])
            with self.assertRaises(groups.Missing):
                groups.create("wisp", "Hidden", cid=cid)
        self.assertEqual(self.path.read_bytes(), before)
        groups.assign("wisp", archive["id"], group["id"])
        self.assertEqual(groups.of("wisp"), {archive["id"]: group["id"]})

    def test_failed_new_thread_save_removes_membership(self):
        group = groups.create("wisp", "Valid")["id"]
        existing = web_chat.new_thread("wisp", "", group=group)
        failure = OSError("save failed")

        def fail(chat):
            self.assertEqual(groups.of("wisp")[chat["id"]], group)
            raise failure

        with mock.patch.object(web_chat, "save", side_effect=fail):
            with self.assertRaises(OSError) as exc:
                web_chat.new_thread("wisp", "", group=group)
            self.assertIs(exc.exception, failure)
        self.assertEqual(groups.of("wisp"), {existing["id"]: group})
        self.assertEqual([c["id"] for c in web_chat.chats("wisp")], [existing["id"]])

    def test_corrupt_storage_is_empty_on_read_and_refuses_every_write(self):
        self.path.parent.mkdir(parents=True)
        for content in ("{", "[]", '{"rev": true, "groups": [], "of": {}}',
                        '{"rev": 0, "groups": [{}], "of": {}}', '{"rev": 0, "groups": [], "of": []}'):
            with self.subTest(content=content):
                self.path.write_text(content)
                self.assertEqual((groups.groups("wisp"), groups.of("wisp"), groups.rev("wisp")), ([], {}, 0))
                for operation, args in ((groups.create, ("A",)), (groups.rename, ("g", "A")),
                                        (groups.move, ("g", None)), (groups.delete, ("g",)),
                                        (groups.assign, ("web-a", None))):
                    with self.assertRaisesRegex(groups.Refused, "wisp.json"):
                        operation("wisp", *args)
                with self.assertRaisesRegex(web_chat.Refused, "wisp.json"):
                    web_chat.new_thread("wisp", "", group="g")
                self.assertEqual(self.path.read_text(), content)
                self.assertEqual(web_chat.chats("wisp"), [])

    def test_membership_saved_before_chat_and_unknown_memberships_preserved(self):
        group = groups.create("wisp", "Alpha")["id"]
        save = web_chat.save

        def check(chat):
            self.assertEqual(groups.of("wisp")[chat["id"]], group)
            save(chat)
            self.assertEqual(web_chat.threads("wisp")[0]["group_id"], group)

        with mock.patch.object(web_chat, "save", side_effect=check):
            chat = web_chat.new_thread("wisp", "", group=group)
        data = json.loads(self.path.read_text())
        data["of"]["web-unknown"] = group
        data["of"]["web-stale"] = "grp-gone"
        web_chat.save({**chat, "id": "web-stale"})
        self.path.write_text(json.dumps(data))
        stale = next(c for c in web_chat.threads("wisp") if c["id"] == "web-stale")
        self.assertIsNone(stale["group_id"])
        groups.rename("wisp", group, "Beta")
        self.assertEqual(json.loads(self.path.read_text())["of"], data["of"])
        self.assertEqual(groups.of("wisp")[chat["id"]], group)
        groups.delete("wisp", group)
        self.assertEqual(json.loads(self.path.read_text())["of"], {"web-stale": "grp-gone"})
        before = web_chat.chats("wisp")
        with self.assertRaises(web_chat.Refused):
            web_chat.new_thread("wisp", "", group=group)
        self.assertEqual(web_chat.chats("wisp"), before)


class ThreadGroupsAppTest(app.AppTest):
    path = "/app/v1/threads/wisp"
    new = "/app/v1/chat/wisp/new"

    def change(self, op, **data):
        result = self.get(f"{self.path}/groups/{op}", method="POST", data=data)
        snapshot = dict(result)
        snapshot.pop("group", None)
        self.assertEqual(snapshot, self.get(self.path))
        self.assertEqual(snapshot["threads_rev"], self.get("/app/v1/instances")["instances"][0]["threads_rev"])
        return result

    def refuse(self, op, status, code, **data):
        self.error(self.api(f"{self.path}/groups/{op}", "POST", data), status, code)

    def test_empty_groups_and_membership_advance_revision_only_on_change(self):
        self.chat([], cid="web-a")
        result = self.get(self.path)
        self.assertEqual(result["groups"], [])
        revisions = [result["threads_rev"]]
        for op, data in (("create", {"name": "Alpha"}), ("create", {"name": "Beta"})):
            result = self.change(op, **data)
            revisions.append(result["threads_rev"])
        a, b = [g["id"] for g in result["groups"]]
        for op, data in (("rename", {"id": a, "name": "Renamed"}),
                         ("move", {"id": b, "after": None}),
                         ("delete", {"id": a}),
                         ("assign", {"cid": "web-a", "group_id": b})):
            result = self.change(op, **data)
            revisions.append(result["threads_rev"])
        self.assertEqual(len(set(revisions)), len(revisions))
        self.assertEqual(self.change("assign", cid="web-a", group_id=b), result)
        self.assertEqual(self.change("move", id=b, after=b), result)
        self.assertEqual(self.change("rename", id=b, name=" Beta "), result)
        self.assertIsNone(self.change("assign", cid="web-a", group_id=None)["threads"][0]["group_id"])

    def test_group_assignment_preserves_flat_rows_kind_pins_order_and_unread(self):
        from supervisor import reminder_threads
        self.paired_since("2026-11-03T12:00:00")
        self.chat([app.turn("assistant", "2026-11-03T14:00:00", "Answer")], cid="web-a")
        self.chat([], cid="web-b", created="2026-11-04")
        self.chat([], cid="web-c", created="2026-11-05")
        with reminder_threads._locked("wisp") as entries:
            entries["rem-1"] = {"cid": "web-a", "title": "Reminder", "opened": "2026-11-03T13:51:00+00:00",
                                "fired": []}
        order.move_thread("wisp", "web-a", None)
        order.set_thread_pin("wisp", "web-a", True)
        before = self.get(self.path)
        unread = self.get("/app/v1/instances")["instances"][0]["unread_threads"]
        self.assertEqual(unread, 1)
        a = self.change("create", name="Alpha", cid="web-a")["group"]["id"]
        b = self.change("create", name="Beta")["group"]["id"]
        after = self.change("assign", cid="web-a", group_id=b)
        self.assertEqual(groups.of("wisp"), {"web-a": b})
        self.assertNotEqual(a, b)
        self.assertEqual(after["order"], "hand")
        self.assertEqual(after["threads"], [{**t, "group_id": b if t["id"] == "web-a" else None}
                                            for t in before["threads"]])
        self.assertEqual({t["id"] for t in after["threads"]}, {"web-a", "web-b", "web-c"})
        self.assertEqual(self.get("/app/v1/instances")["instances"][0]["unread_threads"], unread)

    def test_missing_and_malformed_requests_preserve_membership(self):
        self.chat([], cid="web-a")
        self.chat([], cid="web-other", instance="kiln")
        main = web_chat.from_chat("wisp", create=True)
        a = self.change("create", name="Alpha", cid="web-a")["group"]["id"]
        b = self.change("create", name="Beta")["group"]["id"]
        self.change("delete", id=b)
        for cid in ("from", "current", main["id"], "web-other", "web-missing"):
            self.refuse("assign", 404, "not_found", cid=cid, group_id=a)
            self.refuse("create", 404, "not_found", name="Gamma", cid=cid)
        self.refuse("assign", 409, "refused", cid="web-a", group_id=b)
        self.refuse("move", 409, "refused", id=a, after=b)
        self.refuse("rename", 409, "refused", id=a, name="MAIN")
        for op, data in (("rename", {"id": b, "name": "Gone"}), ("delete", {"id": b}),
                         ("move", {"id": b, "after": None})):
            self.refuse(op, 404, "not_found", **data)
        for op, data in (("create", {"name": 1}), ("create", {"name": "Gamma", "cid": None}),
                         ("assign", {"cid": "web-a"}), ("assign", {"cid": "web-a", "group_id": []}),
                         ("move", {"id": a}), ("move", {"id": a, "after": False}), ("delete", {})):
            self.refuse(op, 400, "bad_request", **data)
        self.error(self.req(f"{self.path}/groups/delete", "POST"), 401, "unpaired")
        self.assertEqual(groups.of("wisp"), {"web-a": a})
        self.assertEqual(groups.rev("wisp"), 3)

    def test_archive_reopen_delete_and_recreate(self):
        a = self.change("create", name="Alpha")["group"]["id"]
        made = self.get(self.new, method="POST", data={"group_id": a})
        cid = made["chat"]["id"]
        self.assertEqual(self.get(self.path)["threads"][0]["group_id"], a)
        with mock.patch.object(web_chat, "_end_at_api", return_value=(404, {"error": {"type": "not_found"}})):
            self.get("/app/v1/chat/wisp/end", method="POST", data={"cid": cid})
        self.assertEqual(self.get(self.path)["threads"], [])
        self.assertEqual(groups.of("wisp"), {cid: a})
        self.get("/app/v1/chat/wisp/reopen", method="POST", data={"cid": cid})
        self.assertEqual(self.get(self.path)["threads"][0]["group_id"], a)
        self.chat([], cid="web-ended", state="ended")
        self.change("assign", cid="web-ended", group_id=a)
        before = web_chat.chats("wisp")
        self.change("delete", id=a)
        self.assertEqual(groups.of("wisp"), {})
        self.assertEqual(json.loads((self.sup / "web/thread-groups/wisp.json").read_text())["of"], {})
        self.assertEqual(web_chat.chats("wisp"), before)
        self.error(self.api(self.new, "POST", {"group_id": a}), 409, "refused")
        self.assertEqual(web_chat.chats("wisp"), before)
        b = self.change("create", name="Alpha")["group"]["id"]
        self.assertNotEqual(a, b)
        self.get("/app/v1/chat/wisp/reopen", method="POST", data={"cid": "web-ended"})
        self.assertEqual([t["group_id"] for t in self.get(self.path)["threads"]], [None, None])

    def test_fork_into_group_and_refuse_deleted_destination(self):
        self.chat([app.turn("assistant", "2026-11-03T14:00:00", "Answer")], cid="web-a", title="Source")
        key = self.get("/app/v1/chat/wisp/web-a")["items"][0]["key"]
        gid = self.change("create", name="Alpha")["group"]["id"]
        data = {"group_id": gid, "fork": {"cid": "web-a", "key": key}}
        cid = self.get(self.new, method="POST", data=data)["chat"]["id"]
        self.assertEqual(groups.of("wisp"), {cid: gid})
        self.assertEqual(web_chat.load(cid)["forked_from"]["cid"], "web-a")
        self.change("delete", id=gid)
        before = web_chat.chats("wisp")
        self.error(self.api(self.new, "POST", data), 409, "refused")
        self.error(self.api(self.new, "POST", {"group_id": 42}), 400, "bad_request")
        self.assertEqual(web_chat.chats("wisp"), before)

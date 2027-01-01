import copy
import io
import json
import plistlib
import threading
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from supervisor import action_ticket, actions, apple_reminders as ar, broker, core, messages_reader as reader, outbox, web_chat
from supervisor.__main__ import main
from supervisor.tests import test_app_api


LISTS = [
    dict(id="l1", title="Shopping List", account="iCloud", writable=True, default=True, open=1),
    dict(id="l2", title="Shopping List", account="Work", writable=True, default=False, open=0),
    dict(id="l3", title="Private", account="iCloud", writable=True, default=False, open=0),
]


def item(identifier="abcdefgh-1", title="Milk", list_id="l1", **fields):
    return dict(id=identifier, title=title, list=list_id, completed=False, completed_at=None,
                created_at="2026-12-22T00:00:00Z", notes=None, url=None, due=None,
                priority="none", repeats=False) | fields


class Fake:
    def __init__(self):
        self.rows = copy.deepcopy(LISTS)
        self.items = [item()]
        self.writes = []
        self.state = "ready"
        self.race = False

    def call(self, op, request=None, **kw):
        assert kw["key"] == reader.REMINDERS_KEY
        request = request or {}
        if op == "reminders-status":
            return json.dumps({"state": self.state})
        if op == "reminders-lists":
            return json.dumps({"lists": self.rows})
        if op == "reminders-items":
            return json.dumps({"items": [r for r in self.items if r["list"] in request["lists"]
                                          and r["completed"] == request["done"]]})
        assert kw["retry"] is False
        self.writes.append((op, request))
        if self.race:
            raise reader.ReaderError("not-allowed", "the item moved to a list outside your grant")
        if op == "reminders-add":
            added = [item(f"new-{i:08d}", row["title"], request["list"]) | row
                     for i, row in enumerate(request["items"])]
            self.items.extend(added)
            return json.dumps({"items": added})
        if op == "reminders-new-list":
            row = dict(id="new", title=request["title"], account="iCloud", writable=True, default=False, open=0)
            self.rows.append(row)
            return json.dumps({"list": row})
        selected = [r for r in self.items if r["id"] in request["ids"]]
        if op == "reminders-edit":
            for row in selected:
                row.update(request["set"])
        elif op == "reminders-remove":
            self.items = [r for r in self.items if r not in selected]
        return json.dumps({"items": selected})


class PureTest(TestCase):
    def test_due(self):
        self.assertEqual(ar.parse_due("2026-12-22"), {"date": "2026-12-22", "time": None})
        self.assertEqual(ar.parse_due("2026-12-22T14:30"), {"date": "2026-12-22", "time": "14:30"})
        local = datetime.fromisoformat("2026-12-22T00:30+13:00").astimezone()
        self.assertEqual(ar.parse_due("2026-12-22T00:30+13:00"),
                         {"date": local.date().isoformat(), "time": local.strftime("%H:%M")})
        self.assertIsNone(ar.parse_due(""))
        for bad in ("today", "2026-02-30", "2026-12-22T30:00", "20261222"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ar.parse_due(bad)

    def test_ids_titles_and_paging(self):
        rows = [item("abcdefgh-1", "Milk"), item("abcdefgh-2", "Milk")]
        self.assertEqual(ar.short_id(rows[0], rows), "abcdefgh-1")
        self.assertEqual(ar.short_id(rows[0], [rows[0], item("ABCDEFGH-2")]), "abcdefgh-1")
        for value in ("Milk", "abcdefgh", "missing"):
            with self.assertRaises(ValueError):
                ar.match_items([value], rows)
        self.assertEqual(ar.match_items(["abcdefgh-2"], rows), ["abcdefgh-2"])
        many = [item(str(i).zfill(12), "x" * 1000) for i in range(10)]
        page = ar.render(many, paged=True)
        self.assertLessEqual(len(page), 6000)
        offset = int(page.rsplit("offset=", 1)[1].rstrip(")"))
        self.assertEqual(offset, 5)
        self.assertEqual(page.count("- [ ] "), offset)
        self.assertEqual(page.splitlines()[-1], "More: apple_reminders_read(offset=5)")
        rest = ar.render(many, offset=offset, paged=True)
        self.assertEqual(rest.count("- [ ] "), 5)
        self.assertNotIn("More:", rest)
        with self.assertRaisesRegex(ValueError, "continuation call is too long"):
            ar.page_text(["x" * 8000, "Tea"], call={"query": "x" * 6000})

    def test_paging_does_not_skip_rest_of_long_note(self):
        rows = [item(notes="0123456789" * 1300), item("other-id", "Tea")]
        expected = ar.render(rows).splitlines()
        heading = "Shopping List (1 open)"
        offset = 0
        pieces = []
        for _ in range(4):
            page = ar.render(rows, offset=offset, paged=True, lists=LISTS[:1])
            self.assertLessEqual(len(page), 6000)
            marker, label, *lines = page.splitlines()
            self.assertEqual(marker, ar.DATA_MARKER)
            self.assertEqual(label, heading)
            if not lines[-1].startswith("More:"):
                pieces.extend(lines)
                break
            offset = int(lines.pop().rsplit("offset=", 1)[1].rstrip(")"))
            pieces.extend(lines)
        self.assertEqual(pieces[-1], expected[-1])
        self.assertEqual("".join(pieces[:-1]), expected[0])

    def test_title_precedence_and_unknown_candidates(self):
        older = item("older-id-1", "Milk", completed=True, completed_at="2026-12-10T12:00:00Z")
        latest = item("latest-id-2", "MILK", completed=True, completed_at="2026-12-20T12:00:00Z")
        opened = item("openmilk-3", " Milk ")
        rows = [older, latest, opened]
        self.assertEqual(ar.match_items([" milk  "], rows), [opened["id"]])
        self.assertEqual(ar.match_items(["MILK"], rows, done=False), [latest["id"]])
        self.assertEqual(ar.match_items(["milk"], rows[:2]), [latest["id"]])
        self.assertEqual(ar.match_items(["milk"], [opened], done=False), [opened["id"]])
        self.assertEqual(ar.match_items(["OLDER-ID"], rows), [older["id"]])
        with self.assertRaisesRegex(ValueError, "Unknown item .OLDER-I."):
            ar.match_items(["OLDER-I"], rows)
        with self.assertRaisesRegex(ValueError, "Ambiguous item.*openmilk.*secondid"):
            ar.match_items(["milk"], rows + [item("secondid-4", "milk")])
        many = [item(f"open-{i:08d}", f"Item {i}") for i in range(23)]
        with self.assertRaises(ValueError) as error:
            ar.match_items(["missing"], many + [older, latest])
        message = str(error.exception)
        self.assertIn("Item 19", message)
        self.assertNotIn("Item 20", message)
        self.assertNotIn("Milk", message)
        self.assertIn("3 more open items", message)

    def test_render_fields_and_order(self):
        due = {"date": "2026-12-30", "time": "09:30"}
        rows = [item("no-date2", "Second", created_at="2026-12-22T12:00:00Z"),
                item("341EBA8E", "Milk\nwhole", due=due, repeats=True, priority="high",
                     url="https://example.com", notes="two\nlines"),
                item("no-date1", "First"),
                item("dateonly", "Bread", due={"date": "2026-12-29", "time": None})]
        self.assertEqual(ar.render(rows).splitlines(), [
            "- [ ] Bread · dateonly · due 2026-12-29",
            "- [ ] Milk whole · 341EBA8E · due 2026-12-30 09:30 · repeats · high · https://example.com · notes: two lines",
            "- [ ] First · no-date1", "- [ ] Second · no-date2"])
        old = item("old-item", "Old", completed=True, completed_at="2026-12-20T18:40:00Z")
        new = item("new-item", "New", completed=True, completed_at="2026-12-21T18:40:00Z")
        local = datetime.fromisoformat(new["completed_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
        self.assertEqual(ar.render([old, new]).splitlines()[0], f"- [x] New · new-item · done {local}")

    def test_permission_problems(self):
        self.assertEqual(ar.problem("reminders-denied"), "SHAFT was refused access to Reminders: allow it in "
                         "System Settings → Privacy & Security → Reminders → SHAFT, on this Mac")
        self.assertTrue(ar.problem("needs-reminders").startswith("SHAFT may not access Reminders yet:"))

    def test_reader_no_retry_and_status_closes(self):
        old = mock.Mock()
        old.ask.side_effect = EOFError()
        with mock.patch.object(reader, "_reader", old), mock.patch.object(reader, "_path", return_value=Path("/fake")), \
                mock.patch.object(reader, "_changed", return_value=False), mock.patch.object(reader, "_keep"), \
                mock.patch.object(reader, "_Reader") as spawn:
            with self.assertRaisesRegex(reader.ReaderError, "read the list before trying again"):
                ar.add("l1", [{"title": "Milk"}], ["l1"])
            old.ask.assert_called_once()
            spawn.assert_not_called()
        with mock.patch.object(reader, "_reader", old), mock.patch.object(reader, "_path", return_value=Path("/fake")), \
                mock.patch.object(reader, "_changed", return_value=False), mock.patch.object(reader, "_keep"), \
                mock.patch.object(reader, "_Reader") as spawn:
            old.ask.side_effect = reader.ReaderError("timeout", "timeout")
            with self.assertRaisesRegex(reader.ReaderError, "read the list before trying again"):
                ar.new_list("New")
            spawn.assert_not_called()
        for state in ("needs-reminders", "reminders-denied"):
            with mock.patch.object(reader, "_reader", old), mock.patch.object(reader, "_keep"), \
                    mock.patch.object(reader, "_path", return_value=Path("/fake")), \
                    mock.patch.object(reader, "_changed", return_value=False):
                old.ask.side_effect = None
                old.ask.return_value = json.dumps({"state": state})
                self.assertEqual(ar.state(), state)
                self.assertIsNone(reader._reader)

    def test_old_app(self):
        with TemporaryDirectory() as tmp:
            app = Path(tmp) / "SHAFT.app"
            info = app / "Contents/Info.plist"
            info.parent.mkdir(parents=True)
            info.write_bytes(plistlib.dumps({"SHAFTMessagesReader": 1, "CFBundleExecutable": "SHAFT"}))
            with mock.patch.object(reader, "APPS", (app,)):
                self.assertIsNotNone(reader.executable())
                self.assertIsNone(reader.executable(reader.REMINDERS_KEY))
                self.assertEqual(ar.state(), "needs-app")
                self.assertIn("Apple Reminders", ar.problem(ar.state()))


class BrokerTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.fake = Fake()
        self.enterContext(mock.patch.object(reader, "call", self.fake.call))
        self.b = broker.Broker("wisp", self.sup, {}, self.sup / "broker.log",
                               root=self.inst / "wisp", share=True)

    def grant(self, *ids):
        core.set_apple_reminders_grants("wisp", [{"list": i, "name": "All lists" if i == "*" else i}
                                                 for i in ids])

    def call(self, suffix, **args):
        return self.b.call("apple_reminders_" + suffix, args)

    def test_grants_and_hidden_list(self):
        for suffix, args in (("read", {}), ("add", {"list": "l1", "items": ["Tea"]}),
                             ("update", {"list": "l1", "items": ["Milk"], "done": True}),
                             ("delete", {"list": "l1", "items": ["Milk"]})):
            self.assertFalse(self.call(suffix, **args)["ok"])
            self.grant("l1")
            args["list"] = "l3"
            result = self.call(suffix, **args)
            self.assertFalse(result["ok"], result)
            self.assertNotIn("Private", result["error"])
            self.grant()
        self.grant("l1")
        self.assertTrue(set(broker.APPLE_REMINDERS_TOOLS) <= {s["function"]["name"] for s in self.b.tool_specs()})
        self.assertTrue(self.call("read", list=" shopping  LIST ")["ok"])
        self.assertNotIn("Private", self.call("read")["result"])
        self.b.grants_allowed = False
        self.assertFalse(self.call("read")["ok"])
        self.assertFalse(self.fake.writes)

    def test_duplicates_ambiguity_and_atomic_refusals(self):
        self.grant("l1")
        result = self.call("add", list="l1", items=[" milk ", "Tea", "TEA"])
        self.assertTrue(result["ok"], result)
        self.assertIn("Already open, not added again:", result["result"])
        self.assertEqual(self.fake.writes[-1][1]["items"], [{"title": "Tea"}])
        self.assertEqual(self.fake.writes[-1][1]["allowed"], ["l1"])
        for args in ({"items": ["Milk", "missing"], "done": True},
                     {"items": ["Milk"], "move_to": "l3"}):
            self.assertFalse(self.call("update", list="l1", **args)["ok"])
        self.assertEqual(len(self.fake.writes), 1)
        self.grant("*")
        ambiguous = self.call("read", list="Shopping List")
        self.assertFalse(ambiguous["ok"])
        self.assertIn("- Shopping List · 1 open · iCloud · id l1", ambiguous["error"])
        self.assertIn("- Shopping List · 0 open · Work · id l2", ambiguous["error"])

    def test_list_labels_and_grouped_query(self):
        self.grant("*")
        self.fake.rows[2]["writable"] = False
        labels = ["- Shopping List · 1 open · iCloud · id l1",
                  "- Shopping List · 0 open · Work · id l2",
                  "- Private · 0 open · iCloud · read-only"]
        self.assertEqual(self.call("read")["result"].splitlines()[1:], labels)
        error = self.call("read", list="unknown")["error"]
        for label in labels:
            self.assertIn(label, error)
        self.grant("l1", "l3")
        self.assertEqual(self.call("read")["result"].splitlines()[1:],
                         ["- Shopping List · 1 open", "- Private · 0 open · read-only"])
        self.fake.items = [item(f"item{i:08d}", "Milk " + "x" * 1000, list_id="l1" if i < 6 else "l3")
                           for i in range(8)]
        page = self.call("read", query="milk")["result"]
        self.assertIn("Shopping List (1 open)", page)
        self.assertEqual(page.splitlines()[-1],
                         'More: apple_reminders_read(list="", done=false, query="milk", offset=5)')
        rest = self.call("read", query="milk", offset=5)["result"]
        self.assertIn("Shopping List (1 open)", rest)
        self.assertIn("Private (0 open)", rest)
        self.assertEqual(rest.count("- [ ] "), 3)

    def test_write_answers_and_title_order(self):
        self.grant("*")
        older = item("older-id", "Milk", completed=True, completed_at="2026-12-19T12:00:00Z")
        latest = item("latest-id", "Milk", completed=True, completed_at="2026-12-20T12:00:00Z")
        self.fake.items.extend([older, latest, item("NEW-0000-old", "Old Tea", completed=True)])
        result = self.call("add", list="l1", items=["Milk", "Tea"])["result"]
        self.assertTrue(result.startswith("Added to Shopping List:\n- [ ] Tea · new-00000"))
        self.assertNotIn(ar.DATA_MARKER, result)
        self.assertTrue(self.call("add", list="l1", items=["Milk"])["result"].startswith("Nothing added:"))
        result = self.call("update", list="l1", items=[" MILK "], done=True)["result"]
        self.assertTrue(result.startswith("Changed in Shopping List:\n" + ar.DATA_MARKER))
        self.assertEqual(self.fake.writes[-1][1]["ids"], ["abcdefgh-1"])
        result = self.call("update", list="l1", items=["milk"], done=False, move_to="l3")["result"]
        self.assertTrue(result.startswith("Moved from Shopping List to Private:\n" + ar.DATA_MARKER))
        self.assertEqual(self.fake.writes[-1][1]["ids"], ["latest-id"])
        self.fake.items.append(item("openmilk", "Milk"))
        result = self.call("delete", list="l1", items=["milk"])["result"]
        self.assertTrue(result.startswith("Deleted from Shopping List (add them again to undo):\n" + ar.DATA_MARKER))
        self.assertEqual(self.fake.writes[-1][1]["ids"], ["openmilk"])

    def test_repeating_completion_response(self):
        self.grant("l1")
        repeated = item(repeats=True, due={"date": "2026-12-30", "time": "09:30"})
        with mock.patch.object(self.b, "_apple_write", return_value=[repeated]):
            result = self.call("update", list="l1", items=["Milk"], done=True)["result"]
        self.assertIn("- [ ] Milk · abcdefgh · this occurrence done · next due 2026-12-30 09:30 · repeats", result)

    def test_call_does_not_hold_grant_lock(self):
        self.grant("l1")
        with mock.patch.object(core, "apple_reminders_lock", side_effect=AssertionError("grant lock taken")):
            self.assertTrue(self.call("read", list="l1")["ok"])

    def test_tool_descriptions(self):
        self.grant("l1")
        specs = {s["function"]["name"]: s["function"] for s in self.b.tool_specs()}
        read = specs["apple_reminders_read"]
        self.assertIn("Granted to you: l1", read["description"])
        self.assertIn("Read before changing", read["description"])
        for tool in broker.APPLE_REMINDERS_WRITE_TOOLS:
            spec = specs[tool]
            self.assertIn("See apple_reminders_read", spec["description"])
            self.assertNotIn("Granted to you:", spec["description"])
            self.assertNotIn("Read before changing", spec["description"])
            self.assertEqual(spec["parameters"]["properties"]["list"]["description"], "list name or id")
        self.assertIn('["Milk", "Eggs", "Bread"]', specs["apple_reminders_add"]["parameters"]["properties"]["items"]["description"])
        for tool in ("apple_reminders_update", "apple_reminders_delete"):
            self.assertIn("done=true", specs[tool]["description"])

    def test_new_list_and_changes(self):
        self.grant("l1")
        self.assertFalse(self.call("add", list="New", items=["Tea"], new_list=True)["ok"])
        self.assertFalse(self.fake.writes)
        self.grant("*")
        self.assertTrue(self.call("add", list="New", items=["Tea"], new_list=True)["ok"])
        self.assertEqual(self.fake.writes[0], ("reminders-new-list", {"title": "New"}))
        self.assertIsNone(self.fake.writes[1][1]["allowed"])
        result = self.call("update", list="New", items=["Tea"], move_to="l1", done=True, notes="test")
        self.assertTrue(result["ok"], result)
        self.assertIn("Tea", self.call("read", list="l1", done=True)["result"])
        result = self.call("delete", list="l1", items=["Tea"])
        self.assertTrue(result["ok"], result)
        self.assertIn("test", result["result"])
        log = (self.sup / "broker.log").read_text()
        self.assertIn("apple_reminders_delete", log)
        self.assertNotIn("Tea", log)
        self.assertNotIn("Milk", log)

    def test_add_failure_reports_created_list_and_allows_retry(self):
        self.grant("*")
        with mock.patch.object(ar, "add", side_effect=reader.ReaderError("failed", "Cannot save items")):
            result = self.call("add", list="New", items=["Tea"], new_list=True)
        self.assertFalse(result["ok"])
        self.assertIn("ReaderError: Cannot save items", result["error"])
        self.assertIn('The list "New" was created and may lack the items.', result["error"])
        self.assertIn("Read it before trying again without new_list.", result["error"])
        self.assertEqual(self.fake.writes, [("reminders-new-list", {"title": "New"})])
        self.assertIn("(no items)", self.call("read", list="New")["result"])
        self.assertTrue(self.call("add", list="New", items=["Tea"])["ok"])
        self.assertEqual([op for op, _ in self.fake.writes], ["reminders-new-list", "reminders-add"])

    def record_delete_cards(self):
        actions.set_asks_first("wisp", True)
        self.grant("l1")
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch.object(self.b, "_check_orders", return_value=(None, "")))

        def deliver(to, file, content, kind, stamp, text, attachments, *, choices, topic, **kw):
            self.card = self.message(stamp.isoformat(), file, text, to=to, kind=kind, read=False,
                                     choices=choices, topic=topic)
        self.enterContext(mock.patch.object(self.b, "_deliver", side_effect=deliver))

    def propose_delete(self, *items):
        r = self.call("delete", list="l1", items=list(items))
        self.assertTrue(r["ok"], r)
        return r["result"].split()[1]

    def redeem_delete(self, ident):
        return self.b.call("action_approved", {"id": ident})

    def test_delete_waits_for_the_app_then_deletes_all_items_once(self):
        self.record_delete_cards()
        self.fake.items.append(item("bcdefghi-2", "Tea", notes="Green"))
        ident = self.propose_delete("Milk", "Tea")
        self.assertEqual(self.card["text"], "To delete from your Apple Reminders list **Shopping List**:"
                                           "\n\n```literal\nMilk\n```\n\n```literal\nTea\nNotes: Green\n```\n\nDelete them?")
        self.assertEqual(self.card["choices"], {"options": [{"label": "Delete", "detail": None},
                                                       {"label": "Don't delete", "detail": None}], "multiple": False})
        self.assertFalse(self.fake.writes)
        path = "/app/v1/chat/wisp/answer"
        body = {"file": self.card["file"], "cid": "from", "mid": "approval", "picked": [0]}
        error = self.error(self.api(path, "POST", body | {"other": "only Tea"}), 400, "bad_answer")
        self.assertEqual(error["message"], "Delete cannot include extra text.")
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("try again")):
            self.error(self.api(path, "POST", body), 409, "refused")
        self.assertEqual(outbox.get("wisp", ident)["state"], "pending")
        with mock.patch.object(web_chat, "background", return_value=("m", "Sent")):
            self.get(path, method="POST", data=body)
        self.assertFalse(self.fake.writes)
        result = self.redeem_delete(ident)
        self.assertTrue(result["ok"], result)
        self.assertIn("Deleted from Shopping List", result["result"])
        self.assertIn("already used", self.redeem_delete(ident)["error"])
        self.assertEqual(self.fake.writes, [("reminders-remove", {
            "ids": ["abcdefgh-1", "bcdefghi-2"], "allowed": ["l1"]})])
        self.assertEqual(self.fake.items, [])

    def test_edited_or_missing_reminder_refuses_the_whole_deletion(self):
        self.record_delete_cards()
        for change in ("edit", "remove"):
            with self.subTest(change=change):
                self.fake.items = [item(), item("bcdefghi-2", "Tea")]
                ident = self.propose_delete("Milk", "Tea")
                action_ticket.approve("confirm", "wisp", ident, datetime.now().isoformat())
                if change == "edit":
                    self.fake.items[-1]["notes"] = "New note"
                else:
                    self.fake.items.pop()
                self.assertIn("missing or changed", self.redeem_delete(ident)["error"])
                self.assertEqual(self.fake.items[0]["title"], "Milk")
        self.assertFalse(self.fake.writes)

    def test_revoked_or_read_only_list_refuses_redemption(self):
        self.record_delete_cards()
        ident = self.propose_delete("Milk")
        action_ticket.approve("confirm", "wisp", ident, datetime.now().isoformat())
        self.grant("l2")
        self.assertIn("unavailable or read-only", self.redeem_delete(ident)["error"])
        self.grant("l1")
        ident = self.propose_delete("Milk")
        action_ticket.approve("confirm", "wisp", ident, datetime.now().isoformat())
        self.fake.rows[0]["writable"] = False
        self.assertIn("unavailable or read-only", self.redeem_delete(ident)["error"])
        self.assertFalse(self.fake.writes)

    def test_overreach_blocks_a_new_card_and_redemption(self):
        self.record_delete_cards()
        ident = self.propose_delete("Milk")
        action_ticket.approve("confirm", "wisp", ident, datetime.now().isoformat())
        actions.overreach("wisp", actions.status("wisp")["history"][-1]["id"])
        self.assertIn("refused after over-reach", self.call("delete", list="l1", items=["Milk"])["error"])
        self.assertIn("refused after over-reach", self.redeem_delete(ident)["error"])
        self.assertFalse(self.fake.writes)

    def test_write_race_and_limit(self):
        self.grant("l1")
        self.fake.race = True
        self.assertIn("outside your grant", self.call("update", list="l1", items=["Milk"], done=True)["error"])
        self.assertEqual(self.fake.writes[-1][1]["allowed"], ["l1"])
        self.fake.race = False
        self.b.counts["apple_reminders_add"] = 29
        self.assertFalse(self.call("delete", list="l1", items=["Milk"])["ok"])
        self.assertEqual(len(self.fake.writes), 1)

    def test_replay(self):
        self.grant("*")
        replay = broker.ReplayBroker("wisp", self.sup, {}, self.sup / "replay.log",
                                    state_root=self.inst / "wisp", start_commit="HEAD",
                                    as_of=datetime(2026, 12, 1), cache={}, cache_lock=threading.Lock(),
                                    billed="trial", tools_log=self.sup / "tools.log")
        for suffix, args in (("add", {"items": ["Tea"]}), ("update", {"items": ["Milk"], "done": True}),
                             ("delete", {"items": ["Tea"]})):
            result = replay.call("apple_reminders_" + suffix, {"list": "l1", **args})
            self.assertTrue(result["ok"], result)
        self.assertIn("Milk", replay.call("apple_reminders_read", {"list": "l1", "done": True})["result"])
        self.assertFalse(self.fake.writes)
        self.assertEqual(json.loads(replay.trace[1]["args"])["items"], ["Milk"])
        self.assertIn("- [x] Milk", replay.trace[1]["result"])
        self.assertIn("- [ ] Tea", replay.trace[2]["result"])
        self.assertNotIn("Milk", (self.sup / "replay.log").read_text())
        self.assertNotIn("Tea", (self.sup / "replay.log").read_text())
        self.assertIn("simulated", json.dumps(replay.trace))
        result = replay.call("apple_reminders_add", {"list": "New", "items": ["Coffee"], "new_list": True})
        self.assertTrue(result["ok"], result)
        self.assertIn("Coffee", replay.call("apple_reminders_read", {"list": "New"})["result"])
        self.assertFalse(self.fake.writes)

    def test_cli(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["apple-reminders", "wisp", "on"]), 0)
            self.assertEqual(main(["apple-reminders", "wisp", "allow", "l1"]), 0)
            with self.assertRaises(SystemExit):
                main(["apple-reminders", "wisp", "deny", "l1"])
            self.assertEqual(main(["apple-reminders", "wisp", "off"]), 0)
            with self.assertRaises(SystemExit):
                main(["apple-reminders", "wisp", "allow", "Shopping List"])
            self.assertEqual(main(["apple-reminders", "wisp", "allow", "l1"]), 0)
            self.assertEqual(main(["apple-reminders", "wisp", "deny", "l1"]), 0)
        self.assertEqual(core.apple_reminders_grants("wisp"), [])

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

from supervisor import apple_reminders as ar, broker, core, messages_reader as reader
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
                priority="none", repeats=False, **fields)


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
        for value in ("Milk", "abcdefgh", "missing"):
            with self.assertRaises(ValueError):
                ar.match_items([value], rows)
        self.assertEqual(ar.match_items(["abcdefgh-2"], rows), ["abcdefgh-2"])
        many = [item(str(i).zfill(12), "x" * 1000) for i in range(10)]
        page = ar.render(many, paged=True)
        self.assertLessEqual(len(page), 6000)
        offset = int(page.rsplit("offset=", 1)[1])
        self.assertGreater(offset, 0)
        self.assertNotEqual(page, ar.render(many, offset=offset, paged=True))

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
        self.assertIn("skipped", result["result"])
        self.assertEqual(self.fake.writes[-1][1]["items"], [{"title": "Tea"}])
        self.assertEqual(self.fake.writes[-1][1]["allowed"], ["l1"])
        for args in ({"items": ["Milk", "missing"], "done": True},
                     {"items": ["Milk"], "move_to": "l3"}):
            self.assertFalse(self.call("update", list="l1", **args)["ok"])
        self.assertEqual(len(self.fake.writes), 1)
        self.grant("*")
        ambiguous = self.call("read", list="Shopping List")
        self.assertFalse(ambiguous["ok"])
        self.assertIn("iCloud, l1", ambiguous["error"])
        self.assertIn("Work, l2", ambiguous["error"])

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
        self.assertNotIn("Milk", json.dumps(replay.trace))
        self.assertNotIn("Tea", json.dumps(replay.trace))
        self.assertIn("simulated", json.dumps(replay.trace))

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

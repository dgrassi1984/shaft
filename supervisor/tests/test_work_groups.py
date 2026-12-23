"""Autonomous work follows its origin thread unless explicitly linked."""
import json
import multiprocessing
from datetime import datetime, timedelta, timezone
from unittest import mock

from supervisor import broker, commitments, core, group_context, jobs, messages, reminders, thread_groups, web_chat
from supervisor import work_groups, reminder_threads
from supervisor.tests import test_app_api

NAME = "wisp"
PROMISE = "promise:c1222-1200-1"


def write_link(name, key, gid, start):
    start.wait(5)
    work_groups.link(name, key, gid, "operator")


class WorkGroupsTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / NAME
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch.object(commitments, "INSTANCES", self.inst))
        self.enterContext(mock.patch.object(commitments, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(jobs, "uncommitted", return_value=set()))
        self.now = datetime.now(timezone.utc)
        self.a = thread_groups.create(NAME, "Planning")
        self.b = thread_groups.create(NAME, "Research")
        self.thread = web_chat.new_thread(NAME, "", group=self.a["id"])
        self.thread["talks"] = ["api-example"]
        web_chat.save(self.thread)
        group_context.set_instructions(NAME, self.a["id"], "Check assumptions.", 0)
        self.row = reminders.create(NAME, "Review", None, by=NAME, source={"cid": "api-example"})
        self.key = "reminder:" + self.row["id"]
        self.promise = {"talk_id": "api-example", "promise": "Send the outline"}
        self.broker = broker.Broker(NAME, self.sup, {}, self.sup / "broker.log", root=self.root, share=True)

    def resolved(self):
        return work_groups.resolve(NAME, {self.key: self.row, PROMISE: self.promise})

    def files(self):
        return {p: p.read_bytes() for root in (self.sup, self.inst) for p in root.rglob("*") if p.is_file()}

    def test_origin_moves_and_explicit_choices(self):
        self.assertEqual(self.resolved(), {k: {"group": self.a, "by": "thread"} for k in (self.key, PROMISE)})
        thread_groups.assign(NAME, self.thread["id"], self.b["id"])
        self.assertEqual(self.resolved(), {k: {"group": self.b, "by": "thread"} for k in (self.key, PROMISE)})
        work_groups.link(NAME, self.key, self.a["id"], "instance")
        self.assertEqual(self.resolved()[self.key], {"group": self.a, "by": "instance"})
        work_groups.link(NAME, self.key, None, "operator")
        self.assertEqual(self.resolved()[self.key], {"group": None, "by": "operator"})
        with self.assertRaisesRegex(work_groups.Refused, "operator chose"):
            work_groups.link(NAME, self.key, self.b["id"], "instance")

    def test_promise_message_origin_and_stale_group(self):
        self.promise = {"message_file": "sent.md"}
        with mock.patch.object(messages, "history", return_value=[
            {"from": NAME, "to": "operator", "file": "sent.md", "talk": "api-example"}]):
            self.assertEqual(self.resolved()[PROMISE]["group"], self.a)
        work_groups.link(NAME, self.key, self.b["id"], "operator")
        with mock.patch.object(work_groups, "forget"):
            thread_groups.delete(NAME, self.b["id"])
        self.assertEqual(self.resolved()[self.key], {"group": self.a, "by": "thread"})
        thread_groups.delete(NAME, self.a["id"])
        self.assertEqual(self.resolved()[self.key], {"group": None, "by": None})
        self.assertEqual(reminders.get(self.row["id"])["status"], "open")
        self.assertIsNone(self.broker.work_context())

    def test_delete_removes_links_and_context(self):
        work_groups.link(NAME, self.key, self.a["id"], "operator")
        thread_groups.delete(NAME, self.a["id"])
        self.assertEqual(work_groups._read(NAME)["of"], {})
        self.assertEqual(self.resolved()[self.key], {"group": None, "by": None})
        self.assertNotIn(self.a["id"], group_context.summary(NAME))

    def test_two_processes_write_without_losing_links(self):
        row = reminders.create(NAME, "Another", None, by=NAME)
        key = "reminder:" + row["id"]
        ctx = multiprocessing.get_context("fork")
        start = ctx.Event()
        processes = [ctx.Process(target=write_link, args=(NAME, k, g["id"], start))
                     for k, g in ((self.key, self.a), (key, self.b))]
        for process in processes:
            process.start()
        start.set()
        for process in processes:
            process.join(5)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(set(work_groups._read(NAME)["of"]), {self.key, key})

    def test_corrupt_store_never_overwritten(self):
        path = work_groups._path(NAME)
        path.parent.mkdir(parents=True)
        path.write_text("{bad")
        self.assertEqual(self.resolved()[self.key]["by"], "thread")
        with self.assertRaises(work_groups.Refused):
            work_groups.link(NAME, self.key, None, "operator")
        self.assertEqual(path.read_text(), "{bad")
        thread_groups.delete(NAME, self.a["id"])
        self.assertEqual(path.read_text(), "{bad")
        self.assertEqual(self.resolved()[self.key], {"group": None, "by": None})

    def test_reminder_opens_in_group_even_if_group_disappears(self):
        due = self.now + timedelta(minutes=5)
        for vanish in (False, True):
            with self.subTest(vanish=vanish):
                row = reminders.create(NAME, "Timed", due.isoformat(), by=NAME, source={"cid": "api-example"})
                with mock.patch.object(reminders, "_now", return_value=due):
                    reminders.fire_due(due)
                    if vanish:
                        original = web_chat.new_thread

                        def disappear(*args, **kwargs):
                            if kwargs.get("group"):
                                thread_groups.delete(NAME, self.a["id"])
                            return original(*args, **kwargs)

                        with mock.patch.object(web_chat, "new_thread", side_effect=disappear):
                            reminder_threads.run_pass(due)
                    else:
                        reminder_threads.run_pass(due)
                cid = reminders.get(row["id"])["thread_id"]
                self.assertTrue(cid)
                self.assertEqual(thread_groups.of(NAME).get(cid), None if vanish else self.a["id"])

    def test_context_for_thread_and_cycle_and_grants(self):
        expected = ("[Context of the group \"Planning\", which this thread is in. "
                    "The operator wrote or confirmed it for every thread of the group. It applies from now on: "
                    "earlier messages here may have been written without it, or under another group's.\n"
                    "Instructions from the operator:\n```\nCheck assumptions.\n```\n]")
        self.assertEqual(group_context.prompt_block(NAME, self.a["id"]), expected)
        with mock.patch("supervisor.pinned_cards.prompt_block", return_value="[Pinned card]"):
            self.assertTrue(self.broker._read_thread(self.thread["id"]).endswith("[Pinned card]\n\n" + expected))
        self.assertIn("call group_context before working on it", work_groups.cycle_text(NAME, self.now))
        plugin = self.root / "plugins/watch"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text(json.dumps({"schedule": {"every_minutes": 10}}))
        (plugin / "main.py").touch()
        work_groups.link(NAME, "job:watch", self.a["id"], "instance")
        (self.root / "inbox/20261222-120000-000000-from-job-watch.md").touch()
        text = self.broker.work_context()
        self.assertIn("for this work:", text)
        self.assertIn("Check assumptions.", text)
        self.assertIn("job:watch", text)
        group_context.propose(NAME, self.a["id"], "decision", "Waiting proposal")
        group_context.add_decision(NAME, self.a["id"], "Old decision")
        old = group_context.get(NAME, self.a["id"])["decisions"][0]["id"]
        group_context.add_decision(NAME, self.a["id"], "Current decision", about=old)
        text = self.broker.work_context()
        self.assertIn("Current decision", text)
        self.assertNotIn("Old decision", text)
        self.assertNotIn("Waiting proposal", text)
        with mock.patch.object(jobs, "SUP_DIR", self.sup):
            self.assertIn(", group Planning", jobs.describe(NAME))
        with mock.patch.object(core, "reminders_enabled", return_value=True):
            self.assertIn(", group Planning", self.broker.call("reminder_list", {})["result"])
        for setting, value in (("as_of", self.now), ("grants_allowed", False)):
            with mock.patch.object(self.broker, setting, value):
                self.assertIsNone(self.broker.work_context())
                offered = {s["function"]["name"] for s in self.broker.tool_specs()}
                self.assertFalse(set(broker.GROUP_TOOLS) & offered)
                self.assertFalse(self.broker.call("group_context", {})["ok"])
        with mock.patch.object(core, "shared_folders", return_value={"example": self.root}):
            group_context.add_source(NAME, self.a["id"], "shared", "shared/example")
        with mock.patch.object(core, "shared_folders", return_value={}):
            before = self.files()
            work_groups.link(NAME, "job:watch", self.a["id"], "operator")
            changed = {p for p, text in self.files().items() if before.get(p) != text}
            self.assertEqual(changed, {work_groups._path(NAME)})   # a link writes no grant or share, only itself
            self.assertIn("Not accessible now", self.broker.work_context())

    def test_cycle_uses_raw_ledger_and_active_reminders(self):
        ledger = self.root / commitments.FILE
        ledger.parent.mkdir(parents=True, exist_ok=True)
        made = {"id": PROMISE.split(":")[1], "event": "made", "at": self.now.isoformat(), "source": "talk",
                "talk_id": "api-example", "promise": "Send the outline", "criterion": "Sent", "made_to": "operator"}

        def write_due(delta):
            ledger.write_text(json.dumps({**made, "due": (self.now + delta).isoformat()}) + "\n")

        with mock.patch.object(commitments, "ledger", side_effect=AssertionError("source check")):
            write_due(timedelta(days=2))
            self.assertIn("call group_context", work_groups.cycle_text(NAME, self.now))
            self.assertIn(PROMISE, work_groups.cycle_text(NAME, self.now))
            write_due(timedelta(hours=23))
            self.assertIn("Check assumptions.", work_groups.cycle_text(NAME, self.now))
            self.assertIn("Check assumptions.", work_groups.cycle_text(NAME, self.now + timedelta(days=1)))
            write_due(timedelta(days=2))
            due = self.now + timedelta(minutes=5)
            row = reminders.create(NAME, "Due", due.isoformat(), by=NAME, source={"cid": "api-example"})
            with mock.patch.object(reminders, "_now", return_value=due):
                reminders.fire_due(due)
                self.assertIn("Check assumptions.", work_groups.cycle_text(NAME, due))
                reminders.snooze(row["id"], by="operator", preset="3d")   # fired once, but no longer in front
                self.assertIn("call group_context", work_groups.cycle_text(NAME, due))
                self.assertNotIn("Check assumptions.", work_groups.cycle_text(NAME, due))
                reminders.finish(row["id"], "done", by="operator")
                self.assertIn("call group_context", work_groups.cycle_text(NAME, due))

    def test_api_link_and_tools(self):
        path = f"/app/v1/work-group/{NAME}"
        self.assertIn("group_context", {s["function"]["name"] for s in self.broker.tool_specs()})
        self.assertIn("Planning", self.broker.call("group_context", {"group": "planning"})["result"])
        self.assertIn(self.key, self.broker.call("group_context", {})["result"])
        self.assertFalse(self.broker.call("link_to_group", {"work": self.key})["ok"])
        self.assertTrue(self.broker.call("link_to_group", {"work": self.key, "group": "Research"})["ok"])
        self.assertEqual(self.get(path, method="POST", data={"work": self.key, "group_id": self.a["id"]}),
                         {"work": self.key, "group": self.a, "group_by": "operator"})
        listed = self.get("/app/v1/reminders")
        self.assertEqual(listed["groups"][NAME], [self.a, self.b])
        self.assertEqual(listed["undated"][0]["group"], self.a)
        self.error(self.api(path, "POST", {"work": self.key}), 400, "bad_request")
        self.error(self.api(path, "POST", {"work": self.key, "group_id": "grp-gone"}), 404, "not_found")

    def test_propose_tool_origin_and_availability(self):
        def offered():
            return {s["function"]["name"] for s in self.broker.tool_specs()}

        def propose(**args):
            return self.broker.call("propose_to_group", {"kind": "decision", "text": "Use version three", **args})

        self.assertIn("propose_to_group", offered())
        self.assertIn("link_to_group", offered())
        self.assertFalse(propose()["ok"])
        self.assertFalse(propose(group="none")["ok"])
        self.assertFalse(propose(group="gone")["ok"])
        self.broker.talk_id = "api-example"
        self.assertTrue(propose()["ok"])
        proposal = group_context.get(NAME, self.a["id"])["proposals"][0]
        self.assertEqual(proposal["from"], {"cid": self.thread["id"], "title": web_chat.title(self.thread)})
        self.assertFalse(propose()["ok"])
        # Models fill the arguments they do not use with an empty string.
        self.assertTrue(propose(group="Research", name="", about="")["ok"])
        self.assertTrue(self.broker.call("propose_to_group", {"kind": "person", "name": "Eva Example"})["ok"])
        self.assertIsNone(group_context.get(NAME, self.b["id"])["proposals"][0]["from"])
        self.assertNotIn("Use version three", self.broker._read_thread(self.thread["id"]))
        self.assertIn("Use version three", self.broker.call("group_context", {"group": "Planning"})["result"])
        self.assertNotIn("Use version three", group_context.prompt_block(NAME, self.a["id"]))
        thread_groups.assign(NAME, self.thread["id"], None)
        self.assertFalse(propose(text="Different")["ok"])
        self.assertTrue(propose(text="Different", group=self.a["id"])["ok"])
        self.assertIsNone(group_context.get(NAME, self.a["id"])["proposals"][-1]["from"])
        for setting, value in (("as_of", self.now), ("grants_allowed", False), ("unavailable", jobs.OFF_IN_JOBS)):
            with self.subTest(setting=setting), mock.patch.object(self.broker, setting, value):
                self.assertNotIn("propose_to_group", offered())
                self.assertNotIn("link_to_group", offered())
                self.assertFalse(propose(group="Planning", text="Denied")["ok"])
                self.assertFalse(self.broker.call("link_to_group", {"work": self.key, "group": "Planning"})["ok"])
        thread_groups.delete(NAME, self.a["id"])
        thread_groups.delete(NAME, self.b["id"])
        self.assertNotIn("propose_to_group", offered())
        self.assertNotIn("link_to_group", offered())
        self.assertFalse(propose(group="Planning")["ok"])

    def test_commitments_api_resolves_jobs_and_ledger_items(self):
        ledger = self.root / commitments.FILE
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(json.dumps({"id": PROMISE.split(":")[1], "event": "made",
                                      "at": self.now.isoformat(), "source": "talk", "talk_id": "api-example",
                                      "promise": "Send the outline", "criterion": "Sent", "made_to": "operator",
                                      "due": (self.now + timedelta(days=2)).isoformat()}) + "\n")
        plugin = self.root / "plugins/watch"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text(json.dumps({"schedule": {"every_minutes": 10}}))
        (plugin / "main.py").touch()
        work_groups.link(NAME, "job:watch", self.b["id"], "instance")
        with mock.patch.object(jobs, "SUP_DIR", self.sup):
            result = self.get(f"/app/v1/commitments/{NAME}")
        self.assertEqual(result["groups"], [self.a, self.b])
        self.assertEqual((result["jobs"][0]["group"], result["jobs"][0]["group_by"]), (self.b, "instance"))
        self.assertEqual((result["commitments"][0]["group"], result["commitments"][0]["group_by"]),
                         (self.a, "thread"))

"""Release notices are decided once per instance, only when they can go out."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import autonomy, core, delete, notices, version


class NoticeFilesTest(unittest.TestCase):
    def test_shipped_files_parse_strictly(self):
        self.assertTrue(notices.shipped())


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup = tmp / "supervisor"
        self.instances = tmp / "instances"
        self.directory = tmp / "notices"
        self.directory.mkdir()
        for name in ("example", "other"):
            (self.instances / name).mkdir(parents=True)
        for obj, attr, value in ((core, "SUP_DIR", self.sup), (core, "INSTANCES", self.instances),
                                 (delete, "SUP_DIR", self.sup), (notices, "DIRECTORY", self.directory)):
            self.enterContext(mock.patch.object(obj, attr, value))
        self.log = self.enterContext(mock.patch.object(core, "log"))
        self.enterContext(mock.patch.object(version, "supervisor_commit", return_value="abc"))
        self.enterContext(mock.patch.object(version, "commit_describe", return_value="v1"))
        self.ready = mock.Mock(return_value=True)
        self.behind = self.enterContext(mock.patch.object(version, "instance", return_value={"template_behind": 0}))

    def ship(self, slug="first", headers="", body="Some change."):
        path = self.directory / f"2026-12-18-{slug}.md"
        path.write_text(f"Title: {slug}\n{headers}\n{body}\n")
        return path.stem

    def inbox(self, name="example"):
        return sorted((self.instances / name / "inbox").glob("*.md"))

    def record(self, name="example"):
        return json.loads((self.sup / "instance-notices" / f"{name}.json").read_text())

    def test_sent_once_even_after_restart(self):
        nid = self.ship()
        delivery = notices.Delivery()
        delivery.tick(["example"], self.ready)
        path, = self.inbox()
        self.assertTrue(path.name.endswith("-from-supervisor-updates.md"))
        self.assertIn("From: supervisor (updates)\nTo: example\nKind: note\n", path.read_text())
        self.assertIn("SHAFT was updated (v1)", path.read_text())
        self.assertEqual(self.record()[nid]["result"], "sent")
        self.assertEqual(self.record()[nid]["file"], path.name)
        row = json.loads((self.sup / "messages.jsonl").read_text())
        self.assertEqual(row["file"], path.name)
        with mock.patch.object(notices, "_read") as read:
            delivery.tick(["example"], self.ready)
            read.assert_not_called()
        notices.Delivery().tick(["example"], self.ready)
        self.assertEqual(self.inbox(), [path])
        self.ready.assert_not_called()
        self.behind.assert_not_called()

    def test_irrelevant_stays_decided(self):
        nid = self.ship(headers="For: mail, calendar\n")
        with mock.patch.object(core, "mail_grants", return_value=[]), \
                mock.patch.object(core, "calendar_grants", return_value=[]) as calendar:
            notices.Delivery().tick(["example"], self.ready)
            self.assertEqual(self.record()[nid]["result"], "not for it")
            calendar.return_value = [{"calendar": "example"}]
            notices.Delivery().tick(["example"], self.ready)
        self.assertEqual(self.inbox(), [])

    def test_several_notices_join_in_name_order(self):
        second = self.ship("second", headers="For: mail, calendar\n")
        first = self.ship("first")
        with mock.patch.object(core, "mail_grants", return_value=[]), \
                mock.patch.object(core, "calendar_grants", return_value=[{}]):
            notices.Delivery().tick(["example"], self.ready)
        path, = self.inbox()
        body = path.read_text()
        self.assertLess(body.index("## first"), body.index("## second"))
        self.assertEqual({row["file"] for row in self.record().values()}, {path.name})
        self.assertEqual(set(self.record()), {first, second})

    def test_template_notice_waits_for_ready_and_known_merged_template(self):
        nid = self.ship(headers="After: template\nFor: mail\n")
        with mock.patch.object(core, "mail_grants", return_value=[{}]) as grants:
            delivery = notices.Delivery()
            self.ready.return_value = False
            delivery.tick(["example"], self.ready)
            self.behind.assert_not_called()
            self.ready.return_value = True
            for behind in (None, 1):
                self.behind.return_value = {"template_behind": behind}
                delivery.tick(["example"], self.ready)
            grants.assert_not_called()
            self.assertEqual(self.inbox(), [])
            self.behind.return_value = {"template_behind": 0}
            delivery.tick(["example"], self.ready)
        self.assertEqual(self.record()[nid]["result"], "sent")

    def test_notice_added_after_startup_waits_for_restart(self):
        first = self.ship()
        delivery = notices.Delivery()
        second = self.ship("second")
        delivery.tick(["example"], self.ready)
        self.assertEqual(set(self.record()), {first})
        notices.Delivery().tick(["example"], self.ready)
        self.assertEqual(set(self.record()), {first, second})
        self.assertEqual(len(self.inbox()), 2)

    def test_baseline_replaces_record_and_sends_nothing(self):
        nid = self.ship()
        notices._write("example", {"old": {"result": "sent"}})
        notices.baseline("example")
        notices.Delivery().tick(["example"], self.ready)
        self.assertEqual(set(self.record()), {nid})
        self.assertEqual(self.record()[nid]["result"], "before it existed")
        self.assertEqual(self.inbox(), [])

    def test_corrupt_record_fails_closed_and_logs_once(self):
        self.ship()
        path = self.sup / "instance-notices" / "example.json"
        path.parent.mkdir(parents=True)
        for invalid in ("broken", "[]"):
            path.write_text(invalid)
            delivery = notices.Delivery()
            self.log.reset_mock()
            delivery.tick(["example"], self.ready)
            delivery.tick(["example"], self.ready)
            self.log.assert_called_once()
            self.assertEqual(self.inbox(), [])
            self.assertEqual(path.read_text(), invalid)

    def test_record_write_failure_does_not_resend(self):
        nid = self.ship()
        delivery = notices.Delivery()
        with mock.patch.object(notices, "_write", side_effect=OSError("disk full")):
            delivery.tick(["example"], self.ready)
            delivery.tick(["example"], self.ready)
        path, = self.inbox()
        delivery.tick(["example"], self.ready)
        self.assertEqual(self.record()[nid]["file"], path.name)
        self.assertEqual(self.inbox(), [path])

    def test_a_deleted_instances_unwritten_record_never_reaches_its_successor(self):
        self.ship()
        self.ship("second", headers="After: template\n")
        self.ready.return_value = False
        delivery = notices.Delivery()
        with mock.patch.object(notices, "_write", side_effect=OSError("disk full")):
            delivery.tick(["example"], self.ready)
        sent = self.inbox()
        delivery.tick([], self.ready)                    # deleted
        notices.baseline("example")                      # created again under the same name
        self.ready.return_value = True
        delivery.tick(["example"], self.ready)
        self.assertEqual(self.inbox(), sent)
        self.assertEqual({row["result"] for row in self.record().values()}, {"before it existed"})

    def test_jobs_feature_does_not_depend_on_git_status(self):
        plugin = self.instances / "example" / "plugins" / "check"
        plugin.mkdir(parents=True)
        (plugin / "main.py").write_text("def run(): return ''\n")
        (plugin / "plugin.json").write_text(json.dumps({"name": "check", "schedule": {"every_minutes": 60}}))
        with mock.patch("supervisor.jobs.uncommitted", return_value=None), \
                mock.patch("supervisor.jobs.instance_root", side_effect=lambda n: self.instances / n):
            self.assertTrue(notices.FEATURES["jobs"]("example"))
            self.assertFalse(notices.FEATURES["jobs"]("other"))

    def test_message_log_failure_does_not_resend_the_inbox_file(self):
        nid = self.ship()
        delivery = notices.Delivery()
        with mock.patch("supervisor.messages.record", side_effect=OSError("disk full")):
            delivery.tick(["example"], self.ready)
        delivery.tick(["example"], self.ready)
        path, = self.inbox()
        self.assertEqual(self.record()[nid]["file"], path.name)

    def test_one_instance_failure_does_not_stop_another(self):
        self.ship(headers="For: mail\n")

        def grants(name):
            if name == "example":
                raise SystemExit("unavailable")
            return [{}]

        with mock.patch.object(core, "mail_grants", side_effect=grants):
            notices.Delivery().tick(["example", "other"], self.ready)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(len(self.inbox("other")), 1)

    def test_delete_owns_the_record(self):
        self.ship()
        notices.baseline("example")
        self.assertIn(self.sup / "instance-notices" / "example.json", delete.own_files("example"))

    def test_bad_files_raise_strictly_but_other_notices_are_delivered(self):
        nid = self.ship()
        bad = self.directory / "2026-12-18-bad.md"
        for content in ("Title: Bad\nUnknown: yes\n\nBody", "Title: Bad\nFor: unknown\n\nBody",
                        "For: mail\n\nBody", "Title: Bad\n\n", "Title: Bad\nAfter: other\n\nBody"):
            bad.write_text(content)
            with self.assertRaisesRegex(ValueError, bad.name):
                notices.shipped()
        bad.rename(self.directory / "bad.md")
        with self.assertRaisesRegex(ValueError, "bad.md"):
            notices.shipped()
        notices.Delivery().tick(["example"], self.ready)
        self.assertEqual(set(self.record()), {nid})

    def test_serve_delivers_while_paused(self):
        self.ship()
        self.sup.mkdir()
        (self.sup / "paused").touch()
        patches = {
            "supervisor.version.record_service": mock.DEFAULT,
            "supervisor.browser.startup_note": mock.Mock(return_value=""),
            "supervisor.autonomy.stop_children_on_signal": mock.DEFAULT,
            "supervisor.autonomy._scheduler_heartbeat": mock.DEFAULT,
            "supervisor.autonomy.drain_tick": mock.Mock(return_value=(None, "")),
            "supervisor.autonomy.instance_names": mock.Mock(return_value=["example"]),
            "supervisor.update_retry.requeue": mock.Mock(return_value=[]),
            "supervisor.autonomy.update_jobs": mock.Mock(return_value=[]),
            "supervisor.calendar_proposals.expire": mock.DEFAULT,
            "supervisor.reminders.fire_due": mock.DEFAULT,
            "supervisor.contacts.tick": mock.DEFAULT,
            "supervisor.autonomy.time.sleep": mock.Mock(side_effect=InterruptedError),
        }
        self.enterContext(mock.patch.object(autonomy, "SUP_DIR", self.sup))
        for target, replacement in patches.items():
            self.enterContext(mock.patch(target, replacement))
        with self.assertRaises(InterruptedError):
            autonomy.serve()
        self.assertEqual(len(self.inbox()), 1)

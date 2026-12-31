"""Work fixture writes must stay inside the fixture."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureWorkTest(unittest.TestCase):
    def test_work_refuses_symlinks_before_any_write(self):
        now = datetime(2026, 11, 3, 15)
        name = "example"
        paths = ["instances", "instances/example", "instances/example/shaft", "instances/example/notes",
                 "instances/example/notes/docs/example-work.md", "instances/example/memory/commitments.jsonl",
                 "sup", "sup/operator-inbox", "sup/messages.jsonl", "sup/supervisor.log",
                 "sup/episode-index/example", "sup/episode-index/example/2026-11-03.json",
                 "sup/operator-inbox/20261103-145500-000000-from-example.md",
                 "sup/operator-inbox/20261103-144500-000000-from-example.md"]
        for folder in ("work", "waits", "web/thread-groups", "web/work-groups"):
            paths += [f"sup/{folder}/example.json",
                      f"sup/{folder}/.example.json.{os.getpid()}.{threading.get_ident()}"]
            if folder != "web/thread-groups":
                paths.append(f"sup/{folder}/example.lock")
        for rel in paths:
            with self.subTest(path=rel), tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary)
                root = base / "instances" / name
                (root / "shaft").mkdir(parents=True)
                (root / "notes/docs").mkdir(parents=True)
                path = base / rel
                outside = base / "outside"
                if path.is_dir():
                    path.rename(outside)
                else:
                    outside.touch()
                    path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(outside)
                with mock.patch.object(fixture, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = now
                    with mock.patch.object(Path, "write_text", side_effect=AssertionError("wrote before refusal")), \
                         mock.patch.object(Path, "mkdir", side_effect=AssertionError("wrote before refusal")), \
                         self.assertRaises(SystemExit):
                        fixture._act_work(base, name)

    def test_work_seeds_a_wait_that_can_be_closed(self):
        from supervisor import app_api, core, waits, work_groups

        name = "example"
        now = datetime(2026, 11, 3, 15, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "instances" / name
            (root / "shaft").mkdir(parents=True)
            (root / "notes/docs").mkdir(parents=True)
            with mock.patch.object(core, "SUP_DIR", base / "sup"), mock.patch.object(work_groups, "link"):
                fixture._act_work(base, name, now=now)
                fixture._act_work(base, name, now=now)
                row, = app_api._waits(name, "")["waits"]
                self.assertEqual(row["what"], "Confirmation of the delivery date")
                self.assertEqual(row["cid"], "from")
                self.assertEqual(datetime.fromisoformat(row["due"]), now + timedelta(days=1))
                waits.close(name, row["id"], "operator", now=now)
                self.assertEqual(app_api._waits(name, "")["waits"], [])

    def test_cli_refuses_work_destinations_before_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "sup").mkdir()
            (base / "sup/messages.jsonl").symlink_to(base / "absent")
            args = ["fixture_server.py", "--dir", str(base), "--port", "8899", "act", "work", "example"]
            with mock.patch.object(sys, "argv", args), mock.patch.object(fixture, "setup") as setup:
                with self.assertRaisesRegex(SystemExit, "refusing fixture symlink"):
                    fixture.main()
                setup.assert_not_called()

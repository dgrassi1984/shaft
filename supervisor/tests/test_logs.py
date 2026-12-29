"""Log rotation through the broker, scheduler, and instance deletion."""
from __future__ import annotations

import gzip
import os
import subprocess
import sys
import tarfile
import threading
import tempfile
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import autonomy, broker, calendar_proposals, delete, logs, recap

WRITER = """
import sys
from pathlib import Path
from supervisor import broker

path = Path(sys.argv[1])
broker.core.SUP_DIR = path.parent
writer = broker.Broker("example", path.parent, {}, path, root=path.parent, share=False)
writer._log_values = lambda: {}
assert sys.stdin.readline() == "go\\n"
for i in range(80):
    writer._log(f"example {sys.argv[2]}-{i}")
"""


class LogTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.base / "broker.log"
        self.path.write_bytes(b"")
        self.enterContext(mock.patch.multiple(logs, ROTATE_BYTES=512, KEEP_BYTES=128))

    def rotate(self):
        with logs.maintenance(self.path):
            logs.rotate(self.path)

    def test_processes_append_while_an_archive_is_being_written(self):
        before = b"".join(f"seed {i}\n".encode() for i in range(100)) + b"partial"
        self.path.write_bytes(before)
        children = []
        for i in range(3):
            proc = self.enterContext(subprocess.Popen(
                [sys.executable, "-c", WRITER, str(self.path), str(i)], stdin=subprocess.PIPE, text=True))
            self.addCleanup(proc.kill)
            children.append(proc)

        write = logs._write

        def write_with_appends(f, data, mode, *, compressed=False):
            if compressed:
                for proc in children:
                    proc.stdin.write("go\n")
                    proc.stdin.flush()
                for proc in children:
                    self.assertEqual(proc.wait(timeout=5), 0)
            return write(f, data, mode, compressed=compressed)

        with mock.patch.object(logs, "_write", side_effect=write_with_appends):
            self.rotate()
        archive, = logs.archives(self.path)
        saved = gzip.decompress(archive.read_bytes())
        live = self.path.read_bytes()
        self.assertTrue(saved.endswith(b"\n"))
        self.assertEqual((saved + live)[:len(before)], before)
        self.assertEqual(Counter(line.split()[-1].decode() for line in (saved + live)[len(before):].splitlines()),
                         Counter(f"{i}-{j}" for i in range(3) for j in range(80)))
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)

    def test_unlocked_append_during_publication_leaves_the_live_log_intact(self):
        self.path.write_bytes(b"seed\n" * 150)
        sync = logs._sync_dir

        def sync_with_append(path):
            if path.name == "log-archive":
                with self.path.open("ab") as f:
                    f.write(b"legacy append\n")
            sync(path)

        with mock.patch.object(logs, "_sync_dir", side_effect=sync_with_append):
            self.rotate()
        self.assertEqual(self.path.read_bytes(), b"seed\n" * 150 + b"legacy append\n")
        self.assertEqual(logs.archives(self.path), [])

    def test_a_failure_after_the_archive_is_named_leaves_no_second_copy(self):
        before = b"seed\n" * 150
        self.path.write_bytes(before)
        with mock.patch.object(logs.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.rotate()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(logs.archives(self.path), [])

    def test_append_into_the_file_just_replaced_is_carried_over(self):
        """A process on code without the lock opens the log, the rotation replaces it, and only then it writes."""
        self.path.write_bytes(b"seed\n" * 150)
        late = self.enterContext(self.path.open("ab"))
        replace = os.replace

        def replace_then_append(source, target):
            replace(source, target)
            late.write(b"late line\n")
            late.flush()

        with mock.patch.object(logs.os, "replace", side_effect=replace_then_append):
            self.rotate()
        archive, = logs.archives(self.path)
        self.assertEqual(gzip.decompress(archive.read_bytes()) + self.path.read_bytes(), b"seed\n" * 150 + b"late line\n")

    def test_broker_still_writes_its_line_if_the_log_lock_cannot_open(self):
        """The audit line matters more than the lock: it is never dropped in silence."""
        writer = broker.Broker("example", self.base, {}, self.path, root=self.base, share=False)
        with mock.patch.object(broker.core, "SUP_DIR", self.base), mock.patch.object(writer, "_log_values", return_value={}), \
                mock.patch.object(logs, "append_lock", side_effect=OSError("read-only")):
            writer._log("example call completed")
        self.assertTrue(self.path.read_bytes().endswith(b"] example call completed\n"))

    def test_a_window_the_live_log_covers_never_opens_an_archive(self):
        """A recap of a quiet instance wants 40 lines and finds two: it must not unpack every archive each time."""
        old = "[2026-01-01 09:00:00] example-other busy\n"
        self.path.write_text(old * 30)
        self.rotate()
        with self.path.open("a") as live:
            live.write("[2026-01-01 12:00:00] example call\n")
        with mock.patch.object(recap, "SUP_DIR", self.base), \
                mock.patch.object(logs, "archives", side_effect=AssertionError("the live log was enough")):
            self.assertEqual(recap._broker("example", "2026-01-01T11:00:00"), ["12:00 call"])

    def test_crash_after_archive_is_published_leaves_all_bytes_in_the_live_log(self):
        before = b"seed\n" * 150
        self.path.write_bytes(before)
        code = """
import os, sys
from pathlib import Path
from supervisor import logs

path = Path(sys.argv[1])
logs.ROTATE_BYTES, logs.KEEP_BYTES = 512, 128
logs.os.replace = lambda *_: os._exit(47)
with logs.maintenance(path):
    logs.rotate(path)
"""
        result = subprocess.run([sys.executable, "-c", code, str(self.path)], timeout=5)
        self.assertEqual(result.returncode, 47)
        self.assertEqual(self.path.read_bytes(), before)
        archive, = logs.archives(self.path)
        self.assertTrue(before.startswith(gzip.decompress(archive.read_bytes())))

    def test_quiet_instance_and_replay_see_older_lines_after_rotation(self):
        old = "[2026-01-01 09:00:00] example old"
        later = "[2026-01-01 10:00:00] example later"
        filler = "[2026-01-01 11:00:00] example-other busy\n" * 15
        self.path.write_text(old + "\n" + filler)
        self.rotate()
        with self.path.open("a") as live:
            live.write(filler)
        self.rotate()
        self.assertEqual(len(logs.archives(self.path)), 2)
        with self.path.open("a") as live:
            live.write(later + "\n")
        self.assertNotIn(old, self.path.read_text())
        reader = broker.Broker("example", self.base, {}, self.path, root=self.base, share=False)
        self.assertEqual(reader._record("tools", limit=2), old + "\n" + later)
        with mock.patch.object(broker.Broker, "_shared_folders", return_value={}):
            replay = broker.ReplayBroker("example", self.base, {}, self.base / "trials" / "broker.log",
                                         state_root=self.base, start_commit="0", as_of=datetime(2026, 1, 1, 9, 30),
                                         cache={}, cache_lock=threading.Lock(), billed="example", tools_log=self.path)
        self.assertEqual(replay._record("tools", limit=1), old)
        with mock.patch.object(recap, "SUP_DIR", self.base):
            self.assertEqual(recap._broker("example", "2026-01-01T08:00:00"), ["09:00 old", "10:00 later"])
        with mock.patch.object(logs, "archives", side_effect=AssertionError("live log was enough")):
            self.assertEqual(reader._record("tools", limit=1), later)

    def test_delete_counts_and_purges_broker_archive_rows_only_for_its_subject(self):
        own = b"[2026-01-01 10:00:00] example old\n"
        other = b"[2026-01-01 10:00:00] example-other mentions example \xff\r\n"
        self.path.write_bytes((own + other) * 20)
        self.rotate()
        archive, = logs.archives(self.path)
        archived = gzip.decompress(archive.read_bytes())
        live = self.path.read_bytes()
        with mock.patch.object(delete, "SUP_DIR", self.base), logs.maintenance(self.path):
            edits = delete.shared_edits("example")
            retained = [(edit, delete._edit(edit, apply=False)) for edit in edits]
            self.assertEqual({edit.path: len(rows) for edit, rows in retained},
                             {self.path: live.count(own), archive: archived.count(own)})
            self.assertEqual(gzip.decompress(archive.read_bytes()), archived)
            backup = delete.archive(delete.Found("example", None, False, None, edits=retained), "20260101-100000")
            with tarfile.open(backup) as tar:
                restored = tar.extractfile(f"purged/log-archive/{archive.stem}").read()
                self.assertEqual(restored, own * archived.count(own))
            for edit, rows in retained:
                self.assertEqual(delete._edit(edit, apply=True), rows)
        self.assertEqual(gzip.decompress(archive.read_bytes()), archived.replace(own, b""))
        self.assertEqual(self.path.read_bytes(), live.replace(own, b""))


class SchedulerLogTest(unittest.TestCase):
    def test_scheduler_keeps_ticking_after_rotation_failure_and_backs_off(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (base / "broker.log").write_bytes(b"old\n")
        for patch in (
            mock.patch.object(autonomy, "SUP_DIR", base),
            mock.patch.object(autonomy, "log"),
            mock.patch.object(autonomy, "stop_children_on_signal"),
            mock.patch.object(autonomy, "_scheduler_heartbeat"),
            mock.patch.object(autonomy, "drain_tick", side_effect=[({}, "draining"), ({}, "draining"), ({}, "drained")]),
            mock.patch.object(autonomy, "relaunch", return_value=0),
            mock.patch.object(calendar_proposals, "expire"),
            mock.patch("supervisor.version.record_service"),
            mock.patch("supervisor.browser.startup_note", return_value=""),
            mock.patch.object(logs, "ROTATE_BYTES", 1),
        ):
            self.enterContext(patch)
        rotate = self.enterContext(mock.patch.object(logs, "rotate", side_effect=OSError("disk full")))
        self.assertEqual(autonomy.serve(poll_s=0), 0)
        rotate.assert_called_once_with(base / "broker.log")
        self.assertEqual(calendar_proposals.expire.call_count, 2)
        failures = [call.args[0] for call in autonomy.log.call_args_list if "rotation failed" in call.args[0]]
        self.assertEqual(failures, ["scheduler: broker.log rotation failed: disk full"])

"""The browser and screen request spool shared across processes."""
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from supervisor import core, hostspool

HOST = "a" * 32
REQUEST = {"id": "b" * 32, "op": "test", "args": {}}
ANSWER = {"ok": True}


def before_wait(spool, *actions):
    watch = spool.watch
    actions = iter(actions)

    @contextmanager
    def wrapped():
        with watch() as wait:
            def notified(seconds):
                next(actions, lambda: None)()
                wait(seconds)

            yield notified

    return mock.patch.object(spool, "watch", wrapped)


class HostSpoolTest(unittest.TestCase):
    def setUp(self):
        self.sup = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.spool = hostspool.Spool("spool", "test host", "gone")
        self.folder = self.sup / "spool"
        self.spool.link(HOST, {})

    def queue_request(self):
        self.spool.write(self.folder / f"request-{REQUEST['id']}.json",
                         {"host": HOST, "expires": time.time() + 10, "request": REQUEST})

    def test_idle_work_does_not_poll_or_mkdir(self):
        with mock.patch.object(Path, "mkdir", autospec=True, side_effect=Path.mkdir) as mkdir, \
                mock.patch.object(self.spool, "locked", wraps=self.spool.locked) as locked:
            self.assertIsNone(self.spool.work(HOST, wait=1))
        mkdir.assert_not_called()
        self.assertLessEqual(locked.call_count, 4)

    def test_exchange_across_processes(self):
        script = """
import json
import sys
import time
from pathlib import Path
from supervisor import core, hostspool
from supervisor.tests.test_hostspool import HOST, before_wait

core.SUP_DIR = Path(sys.argv[1])
spool = hostspool.Spool("spool", "test host", "gone")
with before_wait(spool, lambda: print("waiting", flush=True)):
    print(json.dumps(spool.exchange({HOST: {}}, "test", {}, time.monotonic() + 7)))
"""
        waiting = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool, before_wait(self.spool, waiting.set):
            started = time.monotonic()
            work = pool.submit(self.spool.work, HOST, 7)
            self.assertTrue(waiting.wait(3))
            with subprocess.Popen([sys.executable, "-c", script, str(self.sup)], stdout=subprocess.PIPE,
                                  text=True) as child:
                readable, _, _ = select.select([child.stdout], [], [], 4)
                self.assertTrue(readable, "exchange did not reach its wait")
                self.assertEqual(child.stdout.readline().strip(), "waiting")
                request = work.result(timeout=3)
                self.assertLess(time.monotonic() - started, 6)
                self.assertEqual((request["op"], request["args"]), ("test", {}))
                self.spool.answer(HOST, request["id"], ANSWER)
                output, _ = child.communicate(timeout=4)
                self.assertEqual(child.returncode, 0)
                self.assertEqual(json.loads(output), {HOST: ANSWER})

    def test_change_between_look_and_wait(self):
        started = time.monotonic()
        with before_wait(self.spool, self.queue_request):
            self.assertEqual(self.spool.work(HOST, wait=6), REQUEST)
        self.assertLess(time.monotonic() - started, 3)

    def test_private_exchange_keeps_request_and_echo_off_disk(self):
        secret = "Fixture-secret!02"
        spool = hostspool.PrivateSpool("spool", "test host", "gone")
        with (ThreadPoolExecutor(max_workers=1) as pool, spool.watch() as changed,
              mock.patch.object(spool, "write", wraps=spool.write) as writes):
            pending = pool.submit(spool.exchange, {HOST: {}}, "test", {"secret": secret}, time.monotonic() + 5)
            for _ in range(10):
                if list(self.folder.glob("request-*.json")):
                    break
                if pending.done():
                    pending.result()
                changed(0.25)
            request = spool.work(HOST, wait=0)
            self.assertIsNotNone(request)
            self.assertEqual(request["args"], {"secret": secret})
            marker, = self.folder.glob("work-*.json")
            self.assertNotIn(secret, marker.read_text())
            reply = {"ok": True, "result": {"echo": secret}}
            spool.answer(HOST, request["id"], reply)
            self.assertEqual(pending.result(timeout=2), {HOST: reply})
            self.assertNotIn(secret, repr(writes.call_args_list))
            self.assertFalse(list(self.folder.glob("answer-*.json")))

    def test_exchange_wakes_when_a_host_goes_quiet(self):
        with mock.patch.object(hostspool, "LIVE_S", 0.25), ThreadPoolExecutor(max_workers=1) as pool:
            self.spool.link(HOST, {})
            pending = pool.submit(self.spool.exchange, {HOST: {}}, "test", {}, time.monotonic() + 6)
            self.assertEqual(pending.result(timeout=3), {HOST: {"ok": False, "message": "gone"}})

    def test_work_watches_the_recreated_folder(self):
        def recreate():
            shutil.rmtree(self.folder)
            self.spool.link(HOST, {})

        actions = iter((recreate, self.queue_request))
        kqueue = select.kqueue

        def open_queue():
            queue = kqueue()
            wrapped = mock.Mock(wraps=queue)

            def control(events, *args):
                if events is None:
                    next(actions)()
                return queue.control(events, *args)

            wrapped.control.side_effect = control
            return wrapped

        started = time.monotonic()
        with mock.patch.object(select, "kqueue", side_effect=open_queue):
            self.assertEqual(self.spool.work(HOST, wait=6), REQUEST)
        self.assertLess(time.monotonic() - started, 3)

    def test_work_does_not_leak_descriptors(self):
        before = len(os.listdir("/dev/fd"))
        for _ in range(40):
            self.assertIsNone(self.spool.work(HOST, wait=0))
        self.assertEqual(len(os.listdir("/dev/fd")), before)

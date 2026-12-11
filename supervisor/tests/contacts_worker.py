"""The Contacts crypto worker kept running for a test module: the real operations without a new Python for each one.

The tests make hundreds of calls and a process each took most of their time. `test_contacts_link` still runs the real
one-call process once (test_real_worker_process)."""
import struct
import subprocess
import threading
from types import SimpleNamespace
from unittest import mock

from supervisor import contacts_link

DRIVER = r"""
import io, struct, sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import importlib.util
import contacts_wire
source = open(sys.argv[1] + "/contacts_crypto.py").read().replace("from .contacts_wire", "from contacts_wire")
worker = {"__name__": "worker"}
exec(compile(source, "contacts_crypto.py", "exec"), worker)
stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
while head := stdin.read(4):
    sys.stdin = SimpleNamespace(buffer=io.BytesIO(stdin.read(struct.unpack(">I", head)[0])))
    answer = contacts_wire.dump(worker["_serve"]())
    stdout.write(struct.pack(">I", len(answer)) + answer)
    stdout.flush()
"""


def keep_worker(python, cleanup):
    """Patch contacts_link to use one worker process until `cleanup` (addModuleCleanup) runs."""
    process = subprocess.Popen([str(python), "-IB", "-c", DRIVER, str(contacts_link.WORKER.parent)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    lock = threading.Lock()

    def run(args, *, input, **_):
        assert args == [str(python), "-IB", str(contacts_link.WORKER)], args
        with lock:
            process.stdin.write(struct.pack(">I", len(input)) + input)
            process.stdin.flush()
            size = struct.unpack(">I", process.stdout.read(4))[0]
            return SimpleNamespace(stdout=process.stdout.read(size))

    def stop():
        process.stdin.close()
        process.wait(10)
        process.stdout.close()

    cleanup(stop)
    patch = mock.patch.object(contacts_link, "subprocess", SimpleNamespace(
        run=run, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError))
    patch.start()
    cleanup(patch.stop)

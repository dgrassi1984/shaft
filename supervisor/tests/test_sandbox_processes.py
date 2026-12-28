"""An instance cannot read the arguments, environment or memory of processes outside its sandbox. macOS gives them to any process
of the same user, so until 2026-12-28 an instance could read what other programs keep there, credentials included.
Run under the real sandbox-exec, with made-up values only."""
from __future__ import annotations

import errno
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from supervisor import sandbox
from supervisor.core import HOME

ENV_VALUE, ARG_VALUE = "example-environment-value", "example-argument-value"
# For each pid: which of the two values the kernel's answer holds, or the errno of a refusal. 38 is the older call.
PROBE = '''
import ctypes, json, sys
sysctl = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).sysctl
sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                   ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
def read(call, pid):
    mib, data = (ctypes.c_int * 3)(1, call, pid), ctypes.create_string_buffer(1 << 20)
    size = ctypes.c_size_t(len(data))
    if sysctl(mib, 3, data, ctypes.byref(size), None, 0):
        return ctypes.get_errno()
    seen = data.raw[:size.value]
    return [b"example-environment-value" in seen, b"example-argument-value" in seen]
'''
REFUSED = [errno.EPERM, errno.EPERM]        # by the sandbox: any other error would prove nothing
READ = PROBE + "print(json.dumps([[read(call, int(pid)) for call in (49, 38)] for pid in sys.argv[1:]]))"
WAIT = "import sys; print('up', flush=True); sys.stdin.read()"
# The instance's own child, started inside its sandbox. (It says "up" first: before exec it is still a copy of its parent.)
OWN_CHILD = PROBE + f'''
import subprocess
with subprocess.Popen([sys.executable, "-I", "-c", {WAIT!r}, "example-argument-value"], stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE, env={{"EXAMPLE": "example-environment-value"}}) as child:
    child.stdout.readline()
    print(json.dumps(read(49, child.pid)))
'''
# A parent that holds a value and starts the sandboxed probe in its own process group.
PARENT = '''
import os, subprocess, sys
profile, probe = sys.argv[1:3]
print(subprocess.run(["/usr/bin/sandbox-exec", "-f", profile, sys.executable, "-I", "-c", probe, str(os.getpid())],
                     capture_output=True, text=True).stdout)
'''


@unittest.skipUnless(sys.platform == "darwin" and Path(sandbox.SANDBOX_EXEC).exists(), "macOS sandbox-exec")
class OtherProcessesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="shaft-sbx-", dir=HOME / "Library" / "Caches")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".tmp").mkdir()
        self.profiles = {"agent": sandbox.profile(self.root, HOME, []), "run": sandbox.run_profile(self.root, HOME),
                         "job": sandbox.job_profile(self.root, HOME, self.root / ".jobs" / "x")}

    def victim(self, wrap=lambda argv: argv) -> int:
        # Python, not /bin/cat: macOS already hides the environment of its own programs.
        proc = subprocess.Popen(wrap([sys.executable, "-I", "-c", WAIT, ARG_VALUE]), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, env={"EXAMPLE": ENV_VALUE}, cwd=self.root, start_new_session=True)
        self.addCleanup(proc.communicate)
        self.assertEqual(proc.stdout.readline(), b"up\n")
        return proc.pid

    def file(self, name: str, profile: str) -> Path:
        path = self.root / ".tmp" / f"{name}.sb"
        path.write_text(profile)
        return path

    def answer(self, argv: list[str]):
        r = subprocess.run(argv, cwd=self.root, capture_output=True, text=True, timeout=120,
                           env={"PATH": "/usr/bin:/bin", "EXAMPLE": ENV_VALUE})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_no_sandbox_reads_another_process(self):
        # Two rules, and the kernel accepts either: with only one of them in the profile the values were still read.
        pid = self.victim()
        read = [sys.executable, "-I", "-c", READ, str(pid)]
        control = self.answer(read)[0]
        self.assertEqual(control[0], [True, True], "the control: outside a sandbox both are readable")
        self.assertIsInstance(control[1], list, "the control: the older call answers too")
        for name, profile in self.profiles.items():
            with self.subTest(profile=name):
                self.assertEqual(self.answer(sandbox.wrap(self.file(name, profile), read))[0], REFUSED,
                                 "an instance read another process's arguments or environment")

    def test_no_sandbox_reads_its_parents(self):
        # `target others` in the rule left the process group readable: the supervisor process that started the run.
        for name, profile in self.profiles.items():
            with self.subTest(profile=name):
                got = self.answer([sys.executable, "-I", "-c", PARENT, str(self.file(name, profile)), READ])
                self.assertEqual(got[0], REFUSED)

    def test_another_run_on_the_same_profile_is_closed_too(self):
        # SHAFT gives each run its broker token in the environment.
        for name, profile in self.profiles.items():
            with self.subTest(profile=name):
                path = self.file(name, profile)
                pid = self.victim(lambda argv: sandbox.wrap(path, argv))
                got = self.answer(sandbox.wrap(path, [sys.executable, "-I", "-c", READ, str(pid)]))
                self.assertEqual(got[0], REFUSED)

    def refused_tool(self, tool: str, *args: str):
        pid = str(self.victim())
        argv = [tool, *(pid if a == "PID" else a for a in args)]
        outside = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        self.assertIn(pid, outside.stdout, f"the control: {tool} works outside a sandbox")
        for name, profile in self.profiles.items():
            with self.subTest(profile=name):
                r = subprocess.run(sandbox.wrap(self.file(name, profile), argv), cwd=self.root,
                                   capture_output=True, text=True, timeout=120)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn(pid, r.stdout)

    def test_pgrep_shows_no_other_process(self):
        # It prints the arguments a system service gives it, and for some programs the environment after them.
        self.refused_tool("/usr/bin/pgrep", "-fl", ARG_VALUE)

    @unittest.skipUnless(Path("/usr/bin/vmmap").exists(), "Apple's developer tools")
    def test_apple_s_memory_tools_open_no_other_process(self):
        self.refused_tool("/usr/bin/vmmap", "-summary", "PID")

    def test_an_instance_still_inspects_its_own_children(self):
        for name, profile in self.profiles.items():
            with self.subTest(profile=name):
                self.assertEqual(self.answer(sandbox.wrap(self.file(name, profile), [sys.executable, "-I", "-c", OWN_CHILD])),
                                 [True, True])


if __name__ == "__main__":
    unittest.main()

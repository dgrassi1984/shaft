"""The SHAFT app's messages reader, as the server runs it: Signal and WhatsApp on this Mac, read-only.
The same process reads and changes Apple Reminders. Stdlib only.

macOS guards both stores (docs/integrations.md "Signal and WhatsApp"), and its permissions belong to a signed app, never
to this Python: the app's own executable is run with `--messages-reader` (apps/shaft/macOS/Messages/
MessagesReader.swift), which answers requests on its standard input. Full Disk Access given to Python instead would
give it to every script on the Mac.

A permission is checked against the process macOS holds responsible, which for a child is its parent's: the app is
spawned as responsible for itself (responsibility_spawnattrs_setdisclaim, what Chromium and LLDB use), so the
permissions the operator gave SHAFT apply, and nothing this process holds does.

One reader answers this process's requests in turn and is closed after KEEP_S without one. Never one process per
request: macOS's permission service keeps each judged process's file open for a while, and some hundred readers in a few
seconds exhaust it, so that it refuses every app's requests until it catches up.

A Reminders change is never sent twice: its caller disables retries.

  call(operation, request)   the answer's bytes, or ReaderError with the reader's own code.
  status()                   {"whatsapp": ..., "signal": ...}: ready, absent, needs-disk-access, needs-keychain, or
                             needs-app when no SHAFT app with a reader is on this Mac.
  allow_reminders()          the Reminders permission state after the Mac's prompt.
  allow_signal()             macOS's own Keychain prompt, at this Mac; waits for the answer.
"""
from __future__ import annotations

import ctypes
import json
import os
import plistlib
import select
import signal
import sys
import threading
import time
from pathlib import Path

FLAG = "--messages-reader"
APPS = (Path("/Applications/SHAFT.app"), Path.home() / "Applications/SHAFT.app")
VERSION = 1
TIMEOUT_S = 30
ASK_TIMEOUT_S = 100                 # `allow-signal` waits for a person at the Mac's own prompt
KEEP_S = 180                        # longer than the watch's pass (SHAFT_WATCH_EVERY_S), so the watch keeps one reader
MAX_ANSWER = 160_000_000
_CLOEXEC_DEFAULT = 0x4000           # POSIX_SPAWN_CLOEXEC_DEFAULT: the child gets its three pipes and nothing else

PROBLEMS = {
    "needs-app": "this Mac has no SHAFT app that can read Signal and WhatsApp: install or update SHAFT in Applications",
    "needs-disk-access": "SHAFT may not read WhatsApp yet: System Settings → Privacy & Security → Full Disk Access → "
                         "SHAFT, on this Mac",
    "needs-keychain": "SHAFT may not read Signal yet: allow it in an instance's Access settings (or with `shaft "
                      "messenger --allow signal`) and choose Always Allow in the window macOS opens on this Mac",
}
REMINDERS_KEY = "SHAFTRemindersReader"
REMINDERS_APP = "this Mac has no SHAFT app that can read Apple Reminders: install or update SHAFT in Applications"
PROBLEMS.update({
    "needs-reminders": "SHAFT may not access Reminders yet: allow Apple Reminders in Access settings "
                       "(or shaft apple-reminders --ask) on this Mac",
    "reminders-denied": "SHAFT was refused access to Reminders: allow it in System Settings → Privacy & Security → "
                        "Reminders → SHAFT, on this Mac",
})
ABSENT = {"whatsapp": "WhatsApp for Mac is not set up on this Mac: install it and link it to your phone",
          "signal": "Signal Desktop is not set up on this Mac: install it and link it to your phone"}


class ReaderError(RuntimeError):
    """The reader could not answer: `code` is a stable word, the text is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def executable(key: str = "SHAFTMessagesReader") -> Path | None:
    """The installed app's executable, when it has a reader: an older app given the flag would open its window."""
    for app in APPS:
        try:
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if info.get(key) == VERSION and isinstance(info.get("CFBundleExecutable"), str):
            return app / "Contents/MacOS" / info["CFBundleExecutable"]
    return None


def _spawn(path: Path, args: list[str], stdin: int, stdout: int) -> int:
    """The child's pid, spawned as responsible for itself, with a minimal environment."""
    lib = ctypes.CDLL(None)
    attr, actions, pid = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()

    def ok(code: int, what: str) -> None:
        if code:
            raise ReaderError("failed", f"the messages reader did not start ({what}: {os.strerror(code)})")
    ok(lib.posix_spawnattr_init(ctypes.byref(attr)), "attributes")
    try:
        ok(lib.posix_spawn_file_actions_init(ctypes.byref(actions)), "files")
        try:
            ok(lib.posix_spawnattr_setflags(ctypes.byref(attr), ctypes.c_short(_CLOEXEC_DEFAULT)), "flags")
            ok(lib.responsibility_spawnattrs_setdisclaim(ctypes.byref(attr), 1), "responsibility")
            for fd, to in ((stdin, 0), (stdout, 1)):
                ok(lib.posix_spawn_file_actions_adddup2(ctypes.byref(actions), fd, to), "pipe")
            ok(lib.posix_spawn_file_actions_addopen(ctypes.byref(actions), 2, b"/dev/null", os.O_WRONLY, 0), "errors")
            argv = [os.fsencode(path), *(a.encode() for a in args)]
            env = [f"{k}={os.environ[k]}".encode() for k in ("HOME", "USER", "LOGNAME", "TMPDIR") if k in os.environ]
            ok(lib.posix_spawn(ctypes.byref(pid), os.fsencode(path), ctypes.byref(actions), ctypes.byref(attr),
                               (ctypes.c_char_p * (len(argv) + 1))(*argv, None),
                               (ctypes.c_char_p * (len(env) + 1))(*env, None)), "start")
        finally:
            lib.posix_spawn_file_actions_destroy(ctypes.byref(actions))
    finally:
        lib.posix_spawnattr_destroy(ctypes.byref(attr))
    return pid.value


class _Reader:
    """One running reader, for one request at a time (the caller holds the lock)."""

    def __init__(self, path: Path):
        ends: list[int] = []
        try:
            self.path, self.mark, self.buffer = path, _mark(path), bytearray()
            ends += os.pipe()
            ends += os.pipe()
            child_in, self.to, self.of, child_out = ends
            self.pid = _spawn(path, [FLAG], child_in, child_out)
        except BaseException as e:
            for fd in ends:
                os.close(fd)
            if isinstance(e, OSError):
                raise ReaderError("failed", f"the messages reader did not start ({e.strerror})") from None
            raise
        os.close(child_in)
        os.close(child_out)
        os.set_blocking(self.to, False)

    def close(self) -> None:
        os.close(self.to)
        os.close(self.of)
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)

    def ask(self, line: bytes, timeout: float) -> bytes:
        deadline, left = time.monotonic() + timeout, memoryview(line)
        self.buffer.clear()

        def wait(readers: list, writers: list) -> None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not any(select.select(readers, writers, [], remaining)):
                raise ReaderError("timeout", f"the messages reader did not answer in {timeout:.0f} s")

        def more() -> None:
            wait([self.of], [])
            if not (chunk := os.read(self.of, 1 << 20)):
                raise EOFError
            self.buffer.extend(chunk)
        while left:
            wait([], [self.to])
            left = left[os.write(self.to, left[:65536]):]
        while (end := self.buffer.find(b"\n")) < 0:
            more()
        head = json.loads(bytes(self.buffer[:end]))
        if not head["ok"]:
            raise ReaderError(str(head["error"]), PROBLEMS.get(str(head["error"]), str(head["message"])))
        size = int(head["bytes"])
        if not 0 <= size <= MAX_ANSWER:
            raise ReaderError("too-large", "the messages reader's answer is too large")
        while len(self.buffer) < end + 1 + size:
            more()
        return bytes(self.buffer[end + 1:end + 1 + size])


_lock = threading.Lock()
_reader: _Reader | None = None
_idle: threading.Timer | None = None


def _mark(path: Path) -> tuple:
    s = path.stat()
    return s.st_ino, s.st_mtime_ns, s.st_size


def _changed(reader: _Reader, path: Path) -> bool:
    """Whether SHAFT was updated since `reader` started (or is being updated now)."""
    try:
        return reader.path != path or reader.mark != _mark(path)
    except OSError:
        return True


def close() -> None:
    """Stop the reader, if one runs."""
    global _reader
    with _lock:
        if _reader is not None:
            _reader.close()
            _reader = None


def _keep() -> None:
    """Close the reader KEEP_S after its last request."""
    global _idle
    if _idle is not None:
        _idle.cancel()
    _idle = threading.Timer(KEEP_S, close)
    _idle.daemon = True
    _idle.start()


def _path(key: str = "SHAFTMessagesReader") -> Path:
    path = executable(key) if sys.platform == "darwin" else None
    if path is None:
        raise ReaderError("needs-app", REMINDERS_APP if key == REMINDERS_KEY else PROBLEMS["needs-app"])
    return path


def call(operation: str, request: dict | None = None, timeout: float = TIMEOUT_S, *,
         key: str = "SHAFTMessagesReader", retry: bool = True) -> bytes:
    """Return the reader's answer, retrying a lost connection only when permitted."""
    global _reader
    path = _path(key)
    line = json.dumps({**(request or {}), "op": operation}).encode() + b"\n"
    with _lock:
        _keep()
        for last in (False, True):
            if _reader is not None and _changed(_reader, path):
                _reader.close()
                _reader = None
            fresh = _reader is None
            if fresh:
                _reader = _Reader(path)
            try:
                answer = _reader.ask(line, timeout)
                if operation == "reminders-status" and json.loads(answer).get("state") in (
                        "needs-reminders", "reminders-denied"):
                    _reader.close()
                    _reader = None
                return answer
            except ReaderError as e:
                # A refusal is remembered for the process it was given to: the next request starts another, so a
                # permission granted since is seen.
                if e.code in ("timeout", "too-large", "needs-disk-access", "needs-keychain",
                              "needs-reminders", "reminders-denied"):
                    _reader.close()
                    _reader = None
                if not retry and e.code in ("timeout", "too-large"):
                    raise ReaderError(e.code, "The change may have been saved; read the list before trying again") from None
                raise
            except (EOFError, OSError, ValueError, KeyError, TypeError):
                _reader.close()
                _reader = None
                if not retry:
                    raise ReaderError("failed", "The change may have been saved; read the list before trying again") from None
                if last or fresh:
                    raise ReaderError("failed", "the messages reader stopped") from None
    raise AssertionError("unreachable")


def allow_signal(timeout: float = ASK_TIMEOUT_S) -> None:
    """Ask for Signal's Keychain item with macOS's prompt, in a reader of its own: the others go on meanwhile."""
    reader = _Reader(_path())
    try:
        reader.ask(b'{"op": "allow-signal"}\n', timeout)
    except (EOFError, BrokenPipeError, ValueError, KeyError, TypeError):
        raise ReaderError("failed", "the messages reader stopped") from None
    finally:
        reader.close()


def status() -> dict[str, str]:
    """What each app's history needs before it can be read. Never a prompt, and never an exception."""
    try:
        found = json.loads(call("status"))
        states = {app: str(found[app]) for app in ("signal", "whatsapp")}
        if any(state.startswith("needs-") for state in states.values()):
            close()      # macOS remembers a refusal for the process it was given to: the next look asks anew
        return states
    except ReaderError as e:
        return {app: e.code for app in ("signal", "whatsapp")}
    except (ValueError, KeyError, TypeError):
        return {app: "failed" for app in ("signal", "whatsapp")}


def problem(app: str, state: str) -> str | None:
    """`state` (status()) in words for the operator; None when the app is ready."""
    if state == "ready":
        return None
    if state == "absent":
        return ABSENT[app]
    return PROBLEMS.get(state, "SHAFT's messages reader did not answer: try again")


def allow_reminders(timeout: float = ASK_TIMEOUT_S) -> dict:
    """Ask macOS for Reminders permission in a reader of its own."""
    reader = _Reader(_path(REMINDERS_KEY))
    try:
        return json.loads(reader.ask(b'{"op": "allow-reminders"}\n', timeout))
    except (EOFError, BrokenPipeError, ValueError, KeyError, TypeError):
        raise ReaderError("failed", "the messages reader stopped") from None
    finally:
        reader.close()

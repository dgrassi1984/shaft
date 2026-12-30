"""The web service's one in-memory Claude setup-token attempt."""

import contextlib
from datetime import date
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

from . import claudecli, core, planchannel

LIMIT_S = 600
URL_WAIT_S = 20
REAP_S = 10          # how long a killed child is waited for
QUIET_S = 1
CODE_DELAY_S = .5
POLL_S = .1
MAX_OUTPUT = 256 * 1024
PROVIDER = "claudecode"
# Strip OSC (including hyperlinks), other terminal strings, CSI and simple escapes.
ESCAPES = re.compile(
    rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)|(?![\[\]PX^_])[ -/]*[0-~])"
)
URL = re.compile(rb"https://claude\.ai/oauth/authorize\?[A-Za-z0-9._~:/?@!$&'()*+,;=%-]+(?=\s|$)")
TOKEN_PREFIX = b"sk-ant-oat"
TOKEN = re.compile(rb"(?<!\S)" + TOKEN_PREFIX + rb"[A-Za-z0-9_-]+(?=\s|$)")
TOKEN_FD = claudecli.OAUTH_TOKEN_FD
# A new session gives us a process group. Attach its controlling tty before exec without preexec_fn in the web's threads.
ATTACH_TTY = ("import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
              "os.execv(sys.argv[1], sys.argv[1:])")


class Refused(Exception):
    """Fixed operator-facing text for a request that conflicts with the attempt."""


class _Failed(Exception):
    """Fixed operator-facing text for a failed attempt."""


class _Cancelled(Exception):
    pass


class _InteractiveLogin:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = None
        self.checked = float("-inf")
        self.logged_in = False

    def _refresh(self, ready):
        logged_in = False
        try:
            status = claudecli.login_status()
            logged_in = isinstance(status, dict) and status.get("loggedIn") is True
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.logged_in = logged_in
                self.checked = time.monotonic()
                self.pending = None
                ready.set()

    def logged_in_now(self):
        with self.lock:
            if time.monotonic() - self.checked < 60:
                return self.logged_in
            if self.pending is None:
                self.pending = threading.Event()
                threading.Thread(target=self._refresh, args=(self.pending,), daemon=True).start()
            ready = self.pending
        ready.wait(2)
        with self.lock:
            return self.logged_in


_interactive_login = _InteractiveLogin()


def plan_status() -> dict:
    long_lived = claudecli.has_oauth_token()
    expires = claudecli.token_expiry() if long_lived else None
    try:
        outage = planchannel.outage(PROVIDER)
    except (OSError, ValueError):
        outage = None
    reason = str(outage.get("reason", "")) if isinstance(outage, dict) else ""
    missing = reason.startswith("Claude login missing")
    if reason.startswith("Claude login expired"):
        login, problem = "expired", "Claude refused the stored sign-in."
    elif expires and expires < date.today():
        login, problem = "expired", "The estimated expiry date has passed."
    elif not long_lived and (missing or not _interactive_login.logged_in_now()):
        login, problem = "missing", None
    else:
        login = "ok"
        problem = "Claude calls are currently unavailable." if outage and not missing else None
    return {"login": login, "long_lived": long_lived, "expires": expires.isoformat() if expires else None,
            "problem": problem}


@contextlib.contextmanager
def _child(argv, **kwargs):
    proc = subprocess.Popen(argv, start_new_session=True, **kwargs)
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            if proc.poll() is None:
                proc.kill()
        try:
            proc.wait(REAP_S)
        except subprocess.TimeoutExpired:   # stuck exiting in the kernel (seen 2026-12-30): not even SIGKILL ends that
            core.log(f"Claude sign-in: its process {proc.pid} was killed but has not ended; going on without it.")
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()


class _Attempt:
    def __init__(self):
        now = time.monotonic()
        self.deadline = now + LIMIT_S
        self.url_deadline = min(now + URL_WAIT_S, self.deadline)
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.url = self.error = self.code = None
        self.submitted = False
        self.state = "none"

    def remaining(self):
        if self.stop.is_set():
            raise _Cancelled
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise _Failed("Claude sign-in timed out. Start again.")
        return min(POLL_S, left)


class Login:
    def __init__(self):
        self._changes = threading.Lock()
        self._lock = threading.Lock()
        self._attempt = self._worker = None
        self._stopping = False

    def status(self):
        with self._lock:
            row = self._attempt
            return {"state": row.state if row else "none",
                    "url": row.url if row and row.state == "waiting" else None,
                    "error": row.error if row else None}

    def start(self, restart=False):
        with self._changes:
            if self._stopping:
                raise Refused("The web service is stopping.")
            with self._lock:
                active = self._worker is not None and self._worker.is_alive()
                if active and self._attempt.stop.is_set():
                    raise Refused("Claude sign-in is still stopping. Try again.")
                busy = active and self._attempt.state not in ("done", "failed")
            if busy and not restart:
                raise Refused("Claude sign-in is already in progress.")
            self._cancel()
            row = _Attempt()
            with self._lock:
                self._attempt = row
                self._worker = threading.Thread(target=self._run, args=(row,), daemon=True, name="claude-login")
                self._worker.start()
        if not row.ready.wait(URL_WAIT_S + 10):
            message = "Claude sign-in did not open. Try again."
            with self._lock:
                # Stop this attempt only. The worker may still be unwinding.
                row.stop.set()
                row.code = row.url = None
                row.state, row.error = "failed", message
            raise Refused(message)
        with self._lock:
            if row.stop.is_set():
                raise Refused("Claude sign-in was cancelled.")
            if row.url:
                return row.url
            raise Refused(row.error or "Claude sign-in did not open. Try again.")

    def submit(self, code):
        with self._lock:
            row = self._attempt
            if row is None or row.state != "waiting":
                raise Refused("No Claude sign-in is waiting for a code.")
            if row.submitted:
                raise Refused("A Claude sign-in code has already been submitted.")
            row.code = code.encode("ascii")
            row.submitted = True
            return row.state

    def _cancel(self):
        with self._lock:
            row, worker = self._attempt, self._worker
            self._attempt = self._worker = None
            if row:
                row.stop.set()
                row.code = None
                row.ready.set()
        if worker:
            worker.join()

    def cancel(self, *, stopping=False):
        with self._changes:
            self._stopping |= stopping
            self._cancel()

    def _run(self, row):
        recovery = []
        try:
            with tempfile.TemporaryDirectory(prefix="shaft-claude-login-") as directory:
                folder = Path(directory).resolve()
                (folder / ".git").mkdir()
                opener = folder / "open"
                opener.write_text("#!/bin/sh\nexit 0\n")
                opener.chmod(0o700)
                env = claudecli.child_env(folder, folder)
                env.pop(claudecli.OAUTH_TOKEN, None)
                env.pop(TOKEN_FD, None)
                env.update(HOME=str(folder), PATH=f"{folder}:{env['PATH']}",
                           BROWSER=str(opener), TERM="xterm-256color")
                binary = str(Path(claudecli.BIN).expanduser().resolve())
                token = self._setup(row, folder, binary, env)
                with self._lock:
                    row.remaining()
                    row.state = "checking"
                    row.code = None
                _check(row, folder, binary, env, token)
            with self._lock:
                row.remaining()
                claudecli.set_oauth_token(token)
                try:
                    planchannel.report_success(lambda title, text: recovery.append((title, text)), PROVIDER)
                except (OSError, ValueError):
                    core.log("Claude sign-in succeeded but the recorded outage could not be cleared.")
                row.state = "done"
        except _Cancelled:
            return
        except Exception as exc:
            with self._lock:
                if not row.stop.is_set():
                    row.error = str(exc) if isinstance(exc, _Failed) else "Claude sign-in could not finish. Try again."
                    row.state = "failed"
        finally:
            with self._lock:
                row.code = None
            row.ready.set()
        for title, text in recovery:
            try:
                _notify(title, text)
            except Exception:
                core.log("Claude sign-in succeeded but the recovery notice could not be sent.")

    def _setup(self, row, folder, binary, env):
        argv = claudecli._seatbelt([binary, "setup-token"], folder, folder)
        # An attempted browser launch must not put the authorize URL in a running helper's argv.
        # Keep Claude itself executable inside the profile, and block shell/browser helpers.
        with (folder / "seatbelt.sb").open("a") as profile:
            profile.write(f"(deny process-exec)\n(allow process-exec (literal {json.dumps(binary)}))\n")
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 1000, 0, 0))
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            os.set_blocking(master, False)
            with _child([sys.executable, "-I", "-c", ATTACH_TTY, *argv], cwd=folder, env=env,
                        stdin=slave, stdout=slave, stderr=slave):
                try:
                    slave_fd, slave = slave, None
                    os.close(slave_fd)
                    return self._read_setup(row, master)
                finally:
                    # First, before _child waits: unread terminal output may keep the child from exiting while it is open.
                    master_fd, master = master, None
                    os.close(master_fd)
        finally:
            try:
                if slave is not None:
                    os.close(slave)
            finally:
                if master is not None:
                    os.close(master)

    def _read_setup(self, row, master):
        output = bytearray()
        last = time.monotonic()
        enter_at = None
        while True:
            wait = row.remaining()
            if not row.url and time.monotonic() >= row.url_deadline:
                raise _Failed("Claude sign-in did not open. Check that Claude Code is installed and try again.")
            ended = False
            if select.select([master], [], [], wait)[0]:
                try:
                    data = os.read(master, 8192)
                except OSError as exc:
                    if exc.errno != errno.EIO:   # PTY hangup on some systems
                        raise
                    data = b""
                ended = not data
                output.extend(data)
                if len(output) > MAX_OUTPUT:
                    del output[:-MAX_OUTPUT]
                if data:
                    last = time.monotonic()
            clean = ESCAPES.sub(b"", output)
            # A match at the live end may be split across reads, even if ANSI came between its pieces.
            complete = ended or time.monotonic() - last >= QUIET_S
            if b"OAuth error:" in clean and (b"wasn't accepted" in clean or b"Press Enter to retry" in clean):
                raise _Failed("Claude did not accept the code. Start again and use the new code.")
            if not row.url:
                match = URL.search(clean)
                if match and TOKEN_PREFIX not in match[0] and (match.end() < len(clean) or complete):
                    with self._lock:
                        if row.stop.is_set():
                            raise _Cancelled
                        row.url = match[0].decode("ascii")
                        row.state = "waiting"
                        row.ready.set()
            tokens = {match[0] for match in TOKEN.finditer(clean) if match.end() < len(clean) or complete}
            if len(tokens) > 1:
                raise _Failed("Claude returned more than one token. Start again.")
            if tokens and row.url:
                return tokens.pop().decode("ascii")
            if ended:
                raise _Failed("Claude sign-in ended before returning a token. Try again.")
            with self._lock:
                code, row.code = row.code, None
            if code is not None:
                if os.write(master, code) != len(code):
                    raise _Failed("Claude could not receive the code. Try again.")
                enter_at = time.monotonic() + CODE_DELAY_S
            if enter_at is not None and time.monotonic() >= enter_at:
                os.write(master, b"\r")
                enter_at = None


def _check(row, folder, binary, env, token):
    # Use a fresh config so setup's local credentials cannot satisfy the check.
    config = folder / "check"
    config.mkdir(mode=0o700)
    mcp = config / "mcp.json"
    mcp.write_text('{"mcpServers":{}}')
    argv = [binary, "-p", "--model", "claude-haiku-5-5", "--output-format", "json", "--max-turns", "1",
            "--tools", "", "--strict-mcp-config", "--mcp-config", str(mcp), "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--setting-sources", "", "--disable-slash-commands",
            "--no-session-persistence", "--system-prompt", "Reply OK."]
    argv = claudecli._seatbelt(argv, folder, config)
    # Only the descriptor number goes in the environment. This handoff can use
    # the regular Claude launch helper once it supports a candidate token.
    read_fd, write_fd = os.pipe()
    try:
        try:
            credential = token.encode("ascii")
            os.set_blocking(write_fd, False)
            if os.write(write_fd, credential) != len(credential):
                raise _Failed("Claude returned a token that could not be checked. Try again.")
        finally:
            os.close(write_fd)
        check_env = {**env, "CLAUDE_CONFIG_DIR": str(config), "HOME": str(config), TOKEN_FD: str(read_fd)}
        with _child(argv, cwd=config, env=check_env, pass_fds=(read_fd,), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            prompt = b"Reply OK.\n"
            while True:
                try:
                    output, _ = proc.communicate(prompt, timeout=row.remaining())
                    break
                except subprocess.TimeoutExpired:
                    prompt = None
            returncode = proc.returncode
        consumed = not os.read(read_fd, 1)
    finally:
        os.close(read_fd)
    try:
        result = json.loads(output)
    except ValueError:
        result = None
    if not (consumed and returncode == 0 and isinstance(result, dict) and result.get("type") == "result"
            and result.get("subtype") == "success" and result.get("is_error") is False
            and result.get("num_turns") == 1 and result.get("result")):
        raise _Failed("Claude could not verify the new token. Try signing in again.")


def _notify(title, text):
    from .broker import notify_provider
    notify_provider(title, text, PROVIDER, core.log)


login = Login()

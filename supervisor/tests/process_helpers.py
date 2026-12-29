"""Assertions for tests that start subprocesses."""
import os
from time import monotonic, sleep


# Prepended to stand-alone test scripts that can outlive their runner.
WATCH_PARENT = """
import os, threading, time

def _watch_parent(parent):
    while parent != 1 and os.getppid() == parent:
        time.sleep(0.05)
    os._exit(0)

threading.Thread(target=_watch_parent, args=(os.getppid(),), daemon=True).start()
"""


def assert_process_gone(test, pid: int, timeout: float = 10) -> None:
    """A killed orphan can still answer kill(pid, 0) as a zombie until launchd reaps it (2026-12-11)."""
    deadline = monotonic() + timeout
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        remaining = deadline - monotonic()
        if remaining <= 0:
            test.fail(f"PID {pid} still exists after {timeout:g} s")
        sleep(min(0.005, remaining))


def plain_usage(reply: dict) -> dict:
    """A plan channel's token counts, without what it says of its model session (planchannel._why_reopened)."""
    return {k: v for k, v in reply["usage"].items() if k != "shaft_session"}

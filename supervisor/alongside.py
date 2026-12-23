"""A live cycle that goes on while the operator talks with its instance (#419).

A reply to the operator pauses the instance's cycle (runner._pause). While he talks aloud that stopped every long job for
the whole conversation (2026-12-23: 28 and 13 minutes), so a cycle then goes on beside the conversation instead:

- its supervisor locks a marker (locks/<name>.alongside) and gives the run lock up. The agent is not told: it is neither
  signalled nor settled, so going alongside costs the conversation nothing;
- while the marker is locked only a process with a reply registered may take the run lock (runner._take_run_lock): an
  update, a sleep or a second cycle finds the instance busy;
- a reply beside it leaves the code, the journal, the core personality and the config lines to it, as it does for
  another reply still running (runner._settle defer_code). The config lines are kept in a file, for the settle that gates;
- when nobody talks any more it takes the run lock back and goes on as any cycle;
- one that ends while he still talks settles its mind at once if no code or config changed, else when he is done.

Only live cycles, and only on a cloud model: one that shares a model server with the conversation would slow it."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from .core import knob, log, on_off

ON, _ = knob("SHAFT_CYCLES_WHILE_TALKING", "on", on_off, "an instance's cycle goes on while the operator talks with it "
             "aloud, if it thinks with a cloud model; off: it waits until the conversation is over", group="Runs and conversations",
             services=("runs", "scheduler"))
TALKING = "talking"                      # api.TalkHolds registers a conversation had aloud as a reply of this kind
_here: dict[str, "Alongside"] = {}       # this process's cycles going on beside a conversation, by instance


def _locks() -> Path:
    from . import runner
    return runner.SUP_DIR / "locks"


def active(name: str) -> bool:
    """A cycle of the instance goes on beside a conversation now. Its marker is locked by its process, so a crashed one
    stops counting at once."""
    if name in _here:
        return True
    try:
        f = (_locks() / f"{name}.alongside").open("r")
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def elsewhere(name: str) -> bool:
    return name not in _here and active(name)


def busy(name: str) -> str | None:
    """What runner.busy_with says of a cycle beside a conversation of another process, between two replies."""
    if not elsewhere(name):
        return None
    return f"live since {_told(name).get('at', '?')}"


def allowed(name: str) -> bool:
    from . import runner
    try:
        return ON and runner.model_server(name) is None
    except (Exception, SystemExit):      # noqa: BLE001 — a config that cannot be read: it waits, as before
        return False


def talking(name: str) -> bool:
    """The operator is talking with the instance aloud, and its cycle may go on meanwhile."""
    from . import runner
    return any(r.startswith(f"{TALKING}-") for r in runner.replying(name)) and allowed(name)


def between_turns(name: str) -> bool:
    """Talking, with no reply waiting or being written: a cycle may start now."""
    from . import runner
    waiting = runner.replying(name)
    return bool(waiting) and all(r.startswith(f"{TALKING}-") for r in waiting) and allowed(name)


@contextlib.contextmanager
def settling(name: str):
    """One settle or commit of an instance at a time, whichever process it is in: a cycle's beside a reply's. Nothing
    that starts a reply waits for it."""
    path = _locks() / f"{name}.settling"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def settle_free(name: str) -> bool:
    """No settle or commit of the instance is under way in another process."""
    try:
        with (_locks() / f"{name}.settling").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
    except FileNotFoundError:
        return True
    except BlockingIOError:
        return False


def _told(name: str) -> dict:
    """What the cycle beside the conversation says of itself in its marker."""
    try:
        told = json.loads((_locks() / f"{name}.alongside").read_text())
        return told if isinstance(told, dict) else {}
    except (OSError, ValueError):
        return {}


def baseline(name: str) -> tuple[datetime, dict[str, int]] | None:
    """(when it began, the sizes of its append-only mind files then) of a cycle going on beside this process's reply:
    what it wrote since is committed with the reply, so secrets are looked for from there (redact.scrub_mind)."""
    if not elsewhere(name) or not (told := _told(name)).get("started"):
        return None
    return datetime.fromisoformat(told["started"]), told.get("marks") or {}


def _config_path(name: str) -> Path:
    return _locks() / f"{name}.config-writes.json"


def leave_config(name: str, writes: list[dict]) -> None:
    """Config lines a reply set beside the cycle, kept for the settle that gates them. Replies settle one at a time
    (runner.settling), and that settle holds the instance alone."""
    if writes:
        path = _config_path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(left_config(name) + list(writes)))
        os.replace(tmp, path)


def left_config(name: str) -> list[dict]:
    try:
        return json.loads(_config_path(name).read_text())
    except FileNotFoundError:
        return []


def config_settled(name: str) -> None:
    _config_path(name).unlink(missing_ok=True)


class Alongside:
    """One live cycle's going beside a conversation, and back. `held`: its run lock (runner._Held)."""

    def __init__(self, name: str, held):
        self.name, self.held = name, held
        self.marker = self.ledger = None
        self.before: dict = {}                   # what the cycle started from (runner._snapshot)
        self.mu = threading.RLock()

    @property
    def on(self) -> bool:
        return self.marker is not None

    def enter(self) -> bool:
        """Go beside the conversation, if there is one: the marker first, then the run lock is let go."""
        with self.mu:
            if self.on:
                return True
            if not talking(self.name):
                return False
            path = _locks() / f"{self.name}.alongside"
            path.parent.mkdir(parents=True, exist_ok=True)
            f = path.open("a+")
            for left in range(20, -1, -1):
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:                  # a reader's instant (active); more than that: not now
                    if not left:
                        f.close()
                        return False
                    time.sleep(0.01)
            self.marker = f
            self._tell()
            _here[self.name] = self
            self.held.release()
        log(f"{self.name}: its cycle goes on while the operator talks with it")
        return True

    def started_from(self, before: dict) -> None:
        self.before = before
        with self.mu:
            if self.on:
                self._tell()

    def _tell(self) -> None:
        started = self.before.get("started")
        told = {"pid": os.getpid(), "at": f"{datetime.now():%H:%M}", "marks": self.before.get("marks") or {},
                **({"started": started.isoformat()} if started else {})}
        self.marker.seek(0)
        self.marker.truncate()
        self.marker.write(json.dumps(told))
        self.marker.flush()

    def hold_ledger(self) -> None:
        """Until it settles, a commit beside it judges only the promises whose source it finds (ledger_mirror.holding)."""
        from . import ledger_mirror
        if self.on and self.ledger is None:
            hold = ledger_mirror.holding(self.name)
            try:
                hold.__enter__()
                self.ledger = hold
            except OSError as e:
                log(f"{self.name}: commitments copy not held beside the conversation: {e}")

    def let_ledger_go(self) -> None:
        hold, self.ledger = self.ledger, None
        if hold is not None:
            hold.__exit__(None, None, None)

    def come_back(self) -> bool:
        """Take the run lock back if nobody wants the instance now; True when it is held again. Never waits."""
        from . import runner
        with self.mu:
            if not self.on:
                return True
            if runner.replying(self.name):
                return False
            try:
                self.held.acquire(wait=False)
            except runner.Busy:
                return False
            self._unmark()
        log(f"{self.name}: its cycle has the instance back after the conversation")
        return True

    def _unmark(self) -> None:
        self.let_ledger_go()
        f, self.marker = self.marker, None
        _here.pop(self.name, None)
        if f is not None:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()

    def leave(self) -> None:
        """The run is over: whatever is left of this is let go."""
        with self.mu:
            if self.on:
                self._unmark()

"""A live cycle that goes on while the operator talks with its instance (#419).

A reply to the operator pauses the instance's cycle (runner._pause). While he talks aloud that stopped every long job for
the whole conversation (2026-12-23: 28 and 13 minutes), so a cycle then goes on beside the conversation instead:

- its supervisor locks a marker (locks/<name>.alongside) and gives the run lock up. The agent goes on: it is neither
  signalled nor settled, and only a file says that it is not alone (.tmp/beside), so going alongside costs the conversation nothing;
- while the marker is locked only a process with a reply registered may take the run lock (runner._take_run_lock): an
  update, a sleep or a second cycle finds the instance busy;
- a reply beside it leaves the code, the journal, the core personality and the config lines to it, as it does for
  another reply still running (runner._settle defer_code). The config lines are kept in a file, for the settle that gates.
  Both write the same files and nothing tells their work apart, so all of it is tested, and undone, together: the
  instance and the operator are told when a reply's change went with it (runner._tell_undone);
- a typed reply in the apps and web chat counts as talking while it is answered (api.CYCLES_BESIDE_TYPED), if the
  instance's code knows of it (runner.knows_beside);
- making a typed reply ready while he writes borrows the instance the same way (preparing, api.PREPARE_BESIDE), but it is
  no reply: it pauses nothing, and only a live cycle's own loop looks for it;
- when nobody talks any more it takes the run lock back and goes on as any cycle;
- one that ends while he still talks settles its mind at once if no code or config changed, else when he is done. The
  marker is let go only once nothing a reply left to it is unchecked (runner._hand_over, under deferring(name)).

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
_preparing_here: dict[str, int] = {}     # typed replies this process is making ready beside a cycle, by instance
_reserved_here: set[str] = set()         # this process's cycles paused for a reply, by instance


def _locks() -> Path:
    from . import runner
    return runner.SUP_DIR / "locks"


def active(name: str) -> bool:
    """A cycle of the instance goes on beside a conversation now. Its marker is locked by its process, so a crashed one
    stops counting at once."""
    return name in _here or _locked(f"{name}.alongside")


def _locked(marker: str) -> bool:
    try:
        f = (_locks() / marker).open("r")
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


def reserved_elsewhere(name: str) -> bool:
    """A cycle of another process is paused for a reply and gets the instance back after it: no other run may slip in
    between two replies, or two cycles would each hold what the other needs."""
    return name not in _reserved_here and _locked(f"{name}.reserved")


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
    """The operator is talking with the instance aloud, or a typed reply counts as that, and its cycle may go on."""
    from . import runner
    return any(r.startswith(f"{TALKING}-") for r in runner.replying(name)) and allowed(name)


def between_turns(name: str) -> bool:
    """Talking, with no reply waiting or being written: a cycle may start now."""
    from . import runner
    waiting = runner.replying(name)
    return bool(waiting) and all(r.startswith(f"{TALKING}-") for r in waiting) and allowed(name)


@contextlib.contextmanager
def prepare(name: str):
    """A typed reply is being made ready and would borrow the instance from its cycle for some seconds. Apart from the
    registered replies (runner.replying): those pause a sleep, a measurement or a battery, and end a cycle's wait."""
    with runner_presence(name):
        _preparing_here[name] = _preparing_here.get(name, 0) + 1
        try:
            yield
        finally:
            _preparing_here[name] -= 1


def runner_presence(name: str):
    from . import runner
    return runner.Presence(name, f"{os.getpid()}-{time.monotonic_ns()}", "prepare", folder="preparing")


def preparing(name: str) -> bool:
    from . import runner
    return bool(runner._held(runner.SUP_DIR / "preparing" / name))


def preparing_here(name: str) -> bool:
    return _preparing_here.get(name, 0) > 0


@contextlib.contextmanager
def settling(name: str, wait: bool = True):
    """One settle or commit of an instance at a time, whichever process it is in: a cycle's beside a reply's. Yields
    False, at once, when `wait` is false and another holds it: a reply beside a cycle never waits for it."""
    with _flock(name, "settling", wait) as got:
        yield got


@contextlib.contextmanager
def deferring(name: str):
    """Held for an instant by a reply leaving its checks to the cycle beside it, and by that cycle while it looks for
    the last time whether anything was left to it: neither can miss the other."""
    with _flock(name, "deferring", True):
        yield


@contextlib.contextmanager
def _flock(name: str, what: str, wait: bool):
    path = _locks() / f"{name}.{what}"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def leave_unscrubbed(name: str, since: datetime, marks: dict[str, int]) -> None:
    """What a reply, or a cycle that lends the instance, wrote goes with the next commit: from where that one must look
    for secrets."""
    folder = _locks() / f"{name}.unscrubbed"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{time.time_ns()}-{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"since": since.isoformat(), "marks": marks}))
    tmp.rename(tmp.with_suffix(".json"))


def unscrubbed(name: str) -> list[tuple[Path, datetime | None, dict[str, int]]]:
    """The records of leave_unscrubbed. One that cannot be read says None: whoever looks starts at the mind's last
    commit anyway (runner._scrub_mind), and what that holds was looked at."""
    out = []
    for path in sorted((_locks() / f"{name}.unscrubbed").glob("*.json")):
        try:
            left = json.loads(path.read_text())
            out.append((path, datetime.fromisoformat(left["since"]), {p: int(n) for p, n in left["marks"].items()}))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:      # empty after a power cut
            log(f"{name}: {path.name} does not say from where to look for secrets, so it is from the last commit: "
                f"{type(e).__name__}: {e}")
            out.append((path, None, {}))
    return out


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
    """One live cycle's going beside a conversation, and back. `held`: its run lock (runner._Held). Another run that a
    reply can pause (a sleep, `live` false) never goes beside one; it only keeps its place while paused (reserve)."""

    def __init__(self, name: str, held, live: bool = True):
        self.name, self.held, self.live = name, held, live
        self.marker = self.ledger = self.reserved = self.shown = None
        self.floor: dict = {}                    # its journal and core before replies could change them (runner._floor)
        self.before: dict = {}                   # what the cycle started from (runner._snapshot)
        self.mu = threading.RLock()

    @property
    def on(self) -> bool:
        return self.marker is not None

    def enter(self, root: Path | None = None, preparation: bool = False) -> bool:
        """Go beside the conversation, if there is one: the marker first, then the run lock is let go. `root`: where
        its agent already runs. The reply must find that said when it gets the lock: told a moment later, the cycle
        could write a file whole from what it had read before a quick reply changed it. Not said: it pauses.
        `preparation`: for a typed reply being made ready (preparing), which a failure here costs nothing but its start. Any reply
        that comes meanwhile is answered beside the cycle, as a typed or spoken one is, from a terminal or a phone's chat too:
        the instance's code was checked to know of it, and .tmp/beside says so to both."""
        with self.mu:
            if self.on:
                return True
            if not self.live or not (preparing(self.name) and allowed(self.name) if preparation else talking(self.name)):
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
            try:
                self._tell()
            except OSError as e:                         # a full disk: it pauses, as without this
                self.marker = None
                f.close()
                log(f"{self.name}: its cycle cannot go on beside the conversation: {e}")
                return False
            if root is not None and not self.show(root):
                self.marker = None
                f.close()
                return False
            _here[self.name] = self
            self.held.release()
        log(f"{self.name}: its cycle goes on while " + ("a typed reply is made ready" if preparation else
                                                        "the operator talks with it"))
        return True

    def reserve(self) -> None:
        """Paused for a reply, the run lock about to be let go: only replies may take the instance until unreserve()."""
        path = _locks() / f"{self.name}.reserved"
        path.parent.mkdir(parents=True, exist_ok=True)
        f = path.open("a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        self.reserved = f
        _reserved_here.add(self.name)

    def unreserve(self) -> None:
        f, self.reserved = self.reserved, None
        if f is not None:
            _reserved_here.discard(self.name)
            f.close()

    def show(self, root: Path) -> bool:
        """Tell the instance's own runs that its cycle works beside the conversation now (background.beside), under
        this process's pid: the agent's own ends before what it wrote is settled.
        False: it could not be said, and nothing is left half said."""
        if self.on and self.shown is None:
            from .core import UnsafePath, safe_write, unlink_beneath
            try:
                safe_write(root, ".tmp/beside", str(os.getpid()))
                safe_write(root, ".tmp/overlap", str(time.time_ns()))     # kept: background.overlapped
                self.shown = root
            except (OSError, UnsafePath) as e:
                with contextlib.suppress(OSError, UnsafePath):
                    unlink_beneath(root, ".tmp/beside")
                with contextlib.suppress(OSError):       # the same full disk
                    log(f"{self.name}: .tmp/beside not written: {e}")
                return False
        return True

    def started_from(self, before: dict) -> None:
        self.before = before
        with self.mu:
            if self.on:
                try:
                    self._tell()
                except OSError as e:                     # a full disk: the cycle goes on, its start unsaid
                    with contextlib.suppress(OSError):
                        log(f"{self.name}: where its cycle began could not be written: {e}")

    def _tell(self) -> None:
        started = self.before.get("started")
        if started:          # should it crash, whoever commits next still looks for secrets from where it began
            leave_unscrubbed(self.name, started, self.before.get("marks") or {})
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
            if runner.replying(self.name) or preparing(self.name):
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
        root, self.shown = self.shown, None
        if root is not None:
            from .core import UnsafePath, safe_write, unlink_beneath
            try:
                unlink_beneath(root, ".tmp/beside")
                safe_write(root, ".tmp/overlap", str(time.time_ns()))
            except (OSError, UnsafePath):
                pass
        if f is not None:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()

    def leave(self) -> None:
        """The run is over: whatever is left of this is let go."""
        with self.mu:
            self.unreserve()
            if self.on:
                self._unmark()

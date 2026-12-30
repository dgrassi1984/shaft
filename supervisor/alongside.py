"""A live cycle that goes on while the operator talks with its instance (#419).

A reply to the operator pauses the instance's cycle (runner._pause). While he talks aloud that stopped every long job for
the whole conversation (2026-12-23: 28 and 13 minutes), so a cycle then goes on beside the conversation instead:

- its supervisor locks a marker (locks/<name>.alongside) and gives the run lock up. The agent goes on: it is neither
  signalled nor settled, and only a file says that it is not alone (.tmp/beside), so going alongside costs the conversation nothing;
- while the marker is locked only a process with a reply registered may take the run lock (runner._take_run_lock): an
  update, a sleep or a second cycle finds the instance busy;
- a reply beside it leaves the code, the journal, the core personality and the config lines to it, as it does for
  another reply still running (runner._settle defer_code). The config lines, and a copy of the code it changed, are kept in
  a file for the settle that gates: if all of it fails together, the reply's part is tested by itself;
- a typed reply in the apps and web chat counts as talking while it is answered (api.CYCLES_BESIDE_TYPED);
- when nobody talks any more it takes the run lock back and goes on as any cycle;
- one that ends while he still talks settles its mind at once if no code or config changed, else when he is done. The
  marker is let go only once nothing a reply left to it is unchecked (runner._hand_over, under deferring(name)).

Only live cycles, and only on a cloud model: one that shares a model server with the conversation would slow it."""
from __future__ import annotations

import base64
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
    """A reply's changes go with the next commit: from where that one must look for secrets."""
    folder = _locks() / f"{name}.unscrubbed"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{time.time_ns()}-{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"since": since.isoformat(), "marks": marks}))
    tmp.rename(tmp.with_suffix(".json"))


def unscrubbed(name: str) -> list[tuple[Path, datetime, dict[str, int]]]:
    out = []
    for path in sorted((_locks() / f"{name}.unscrubbed").glob("*.json")):
        left = json.loads(path.read_text())
        out.append((path, datetime.fromisoformat(left["since"]), left["marks"]))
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
        only_config(name, left_config(name) + list(writes))


def only_config(name: str, writes: list[dict]) -> None:
    """Exactly these are left."""
    path = _config_path(name)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(writes))
    os.replace(tmp, path)


def left_config(name: str) -> list[dict]:
    try:
        return json.loads(_config_path(name).read_text())
    except FileNotFoundError:
        return []


def config_settled(name: str) -> None:
    _config_path(name).unlink(missing_ok=True)


def _code_path(name: str) -> Path:
    return _locks() / f"{name}.replies-code.json"


def leave_code(name: str, base: dict, found: dict, after: dict) -> None:
    """What changed in the code while a reply ran beside the cycle (`found` -> `after`), kept for the settle that gates it:
    tested by itself if it fails with the rest (runner._replies_alone). `base`: the approved code. The cycle writes the same
    files, so what it wrote in that time is in it too: nothing tells them apart."""
    paths = [p for p in found.keys() | after.keys() if found.get(p) != after.get(p)]
    if not paths or any(not isinstance(b, bytes) for code in (base, found, after) for b in code.values()):
        return            # a link where a folder was reads as all its files deleted: no copy of that
    left = left_code(name)
    for p in paths:
        left[p] = (left[p][0] if p in left and not left[p][2] else base.get(p), after.get(p), "")
    _write_code(name, left)


def _write_code(name: str, left: dict) -> None:
    path = _code_path(name)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    text = json.dumps({p: [*(None if b is None else base64.b64encode(b).decode() for b in (old, new)), held]
                       for p, (old, new, held) in left.items()})
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def left_code(name: str) -> dict[str, tuple[bytes | None, bytes | None, str]]:
    """By file: its approved bytes and the ones a reply left (None: no such file), and the held change it waits with
    ("": it is of the settle to come)."""
    try:
        left = json.loads(_code_path(name).read_text())
    except FileNotFoundError:
        return {}
    return {p: (*(None if b is None else base64.b64decode(b) for b in (old, new)), held)
            for p, (old, new, held) in left.items()}


def forget_code(name: str) -> None:
    _code_path(name).unlink(missing_ok=True)


def keep_code(name: str, held: dict[str, list[str]], just_held: bool) -> None:
    """Of the copy, only what waits with a change still held is kept (`held`: its id -> its files, oldest first).
    `just_held`: the settle just done held its change, the newest: its part of the copy waits with it."""
    left, kept = left_code(name), {}
    for p, (old, new, waits) in left.items():
        now_with = [waits] if waits else list(held)[-1:] if just_held else []
        if with_id := next((i for i in now_with if p in held.get(i, ())), None):
            kept[p] = (old, new, with_id)
    if not kept:
        forget_code(name)
    elif kept != left:
        _write_code(name, kept)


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

    def enter(self, root: Path | None = None) -> bool:
        """Go beside the conversation, if there is one: the marker first, then the run lock is let go. `root`: where
        its agent already runs. The reply must find that said when it gets the lock: told a moment later, the cycle
        could write a file whole from what it had read before a quick reply changed it. Not said: it pauses."""
        with self.mu:
            if self.on:
                return True
            if not self.live or not talking(self.name):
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
        log(f"{self.name}: its cycle goes on while the operator talks with it")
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

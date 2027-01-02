"""One sandboxed run of an instance, and everything the supervisor enforces around it.

Before: take the instance's run lock, settle code an earlier run left unsettled (_reconcile),
snapshot its code, journal and core personality, start a broker. After: end the run's whole
process group, stop the broker, restore the journal if it was rewritten (append-only), restore
the core personality if it changed too soon, run the test gate on code changes (revert on
failure), commit the instance's state to its branch.

A terminal conversation is different: its process stays up while it waits for the operator,
so it holds the lock (and is checked and committed) one reply at a time — an open but quiet
`shaft talk` never blocks the API or a write-up. Open conversations register themselves
(open_conversations): autonomous cycles run while a conversation waits for the operator,
pause only while a reply is being written and resume after, and every run sees the open
conversations so no journal write-up closes one still going on.

Streamed voice and web chat keep separate agents the same way (Warm): one process per mode and
conversation, held and checked one reply at a time, started again when the code it runs is no longer the
approved code; `shaft update` and `shaft delete` end a quiet one from their own process (end_warm).
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import fcntl
import json
import os
import queue
import re
import select
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from . import alongside, core, gate, localmodel, protected, sandbox
from .broker import Broker
from .core import (API_TALKS, BROKER_MAX_CALLS, err_text, DOCS_COPY, EMBED_PORT, CORE_MIN_HOURS, CYCLE_TIMEOUT_S, HOME, INSTANCES,
                   LLM_PORTS, PROJECT, PYTHON, SLEEP_TIMEOUT_S, SUP_DIR, TreeTooBig, UnsafePath,
                   commit_state, describe_knobs, git_wt, instance_config, instance_root, journal_note, list_beneath,
                   log, safe_mkdir, safe_read, safe_read_bytes, safe_write, safe_write_bytes, secrets_env, set_aside, unlink_beneath)

CORE_RE = re.compile(r"^## Core\n(.*?)(?=^## |\Z)", re.M | re.S)


class Busy(Exception):
    pass


_run_lock_guard = threading.RLock()
_run_locks: dict[str, str] = {}   # locks held by this process, including its broker threads
# The API's replies to different threads of one instance run at once (2026-12-14: a question waited 37 minutes in a
# day for answers in other threads). They share one hold of the run lock, taken by the first and given up by the last
# (run_lock, shared=True); voice and Co-work turns too (2026-12-18); an autonomous run or a terminal talk still holds it alone. By instance:
# {"f": the locked file (None while the first reply is still taking it), "n": replies holding it}.
_shared: dict[str, dict] = {}
_shared_changed = threading.Condition(_run_lock_guard)
# Each instance's start and settle of a run, one at a time in this process: two replies running at once never
# reconcile, snapshot, gate or commit together (their memory writes are in line in the agent: tools.mind_writes).
_settling: dict[str, threading.Lock] = {}
# Replies of an instance started and not settled yet, and the config lines the ones that settled while others still
# ran left for the last to gate (_settle defer_code). Both under settling(name).
_unsettled: dict[str, int] = {}
_deferred_config: dict[str, list[dict]] = {}
# What the first of the instance's unsettled replies started from ("before"), and whether one that settled left its
# checks to the last ("deferred"). The journal and the core personality are checked against it whoever settles last: a
# later reply's own start already holds what the first one wrote. Under settling(name).
_reply_group: dict[str, dict] = {}


_last_launch: dict[str, str] = {}   # by instance: the second its last run launched in (_distinct_second)


def _distinct_second(name: str) -> None:
    """Wait, under settling(name), until this run's launch is in a second of its own: a broker run is named by the
    second it started in (served.Record, usage), and two replies started in one second were one run, closed by the
    first to end."""
    while (now := f"{datetime.now():%Y-%m-%dT%H:%M:%S}") == _last_launch.get(name):
        time.sleep(0.05)
    _last_launch[name] = now


def _settled_reply(name: str, held) -> None:
    """A shared reply is no longer one of the instance's unsettled replies (its settle, or its end without one)."""
    if getattr(held, "unsettled", False):
        held.unsettled = False
        if (left := _unsettled.get(name, 0) - 1) > 0:
            _unsettled[name] = left
        else:
            _unsettled.pop(name, None)
            _reply_group.pop(name, None)


def _unsettled_reply(name: str, held, before: dict) -> None:
    """Count a shared reply that has just taken its baseline among the unsettled ones; under settling(name)."""
    group = _reply_group.setdefault(name, {"before": before, "deferred": False})
    before.update({k: group["before"][k] for k in ("journal", "core") if k in group["before"]})
    _unsettled[name] = _unsettled.get(name, 0) + 1
    held.unsettled = True


def _leave_unsettled(name: str, root: Path, held) -> None:
    """A shared reply ends without a settle of its own (its launch was refused, its driver failed): what it and the
    others wrote is settled all the same, whole by the last of them, against what the first one started from."""
    with settling(name):
        if name not in _reply_group or not getattr(held, "unsettled", False):
            return
        if getattr(held, "writes", None) is None and not _reply_group[name]["deferred"]:
            return _settled_reply(name, held)            # its agent never ran, and nothing was left to it
        _settle_shared(name, held, partial(_settle, name, root, "api", _reply_group[name]["before"], []),
                       held.writes() if getattr(held, "writes", None) else [])


def _settle_shared(name: str, held, settle, writes: list[dict]) -> bool:
    """Settle one of the API's replies that may run beside others; under settling(name). `settle`: _settle with what
    the reply did. While another still runs, the code and config lines are left for the last one to check."""
    if _unsettled.get(name, 0) <= 1 and alongside.active(name):      # the last reply, but a cycle goes on beside it
        if _left_to_cycle(name, _deferred_config.get(name, []) + writes):
            _deferred_config.pop(name, None)
            _settled_reply(name, held)
            return settle([], defer_code=True)
    defer, carried = _unsettled.get(name, 0) > 1, []
    if defer:
        _reply_group[name]["deferred"] = True
        _deferred_config.setdefault(name, []).extend(writes)
        writes = []
    else:
        carried = _deferred_config.pop(name, [])
        writes = carried + writes
    _settled_reply(name, held)
    try:
        return settle(writes, defer_code=defer)
    except BaseException:
        if carried:      # not gated: kept for the next reply's settle rather than lost
            _deferred_config.setdefault(name, [])[:0] = carried
        raise


def _left_to_cycle(name: str, writes: list[dict]) -> bool:
    """Leave a reply's code, journal, core and config lines to the settle of the cycle beside the conversation
    (alongside.py). False when that cycle has just ended: the reply then checks them itself."""
    with alongside.deferring(name):
        if not alongside.active(name):
            return False
        alongside.leave_config(name, writes)
        return True


def settling(name: str) -> threading.Lock:
    with _run_lock_guard:
        return _settling.setdefault(name, threading.Lock())


def sharing(name: str) -> int:
    """How many of this process's replies hold the instance together now (run_lock shared=True); 0: none."""
    with _run_lock_guard:
        return _shared[name]["n"] if name in _shared and _shared[name].get("f") else 0


_replies_here: dict[str, int] = {}   # replies to the operator this process has registered (Reply), by instance


_measuring_here: set[str] = set()   # instances this process's measurement has lent to a reply (_YieldToReplies)


def _measuring_elsewhere(name: str) -> bool:
    """A measurement in another process gave this instance to a reply and is still owed it: the marker file is locked
    by its process for as long as it is lent — a crashed one stops counting at once, and a reused pid never counts."""
    if name in _measuring_here:
        return False
    try:
        f = (SUP_DIR / "locks" / f"{name}.measuring").open("r")
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


@contextmanager
def run_lock(name: str, wait: bool, kind: str = "", shared: bool = False, join_if=None):
    """One run per instance at a time (a conversation and an autonomous cycle never overlap). While a measurement has
    lent the instance to a reply, only a process with a reply registered for it may take it: a wake, sleep, update or
    backfill slipping into that gap would judge the same cycle twice or rewrite the judgments under it (Codex review,
    2026-12-02); it waits as for a busy instance, or is told Busy.

    `shared` (the API's replies): replies of this process hold it together, the first taking it and the last giving it
    up. One joins a hold already taken only while `join_if()` says so (no code left unsettled by the replies running:
    its start would settle their edits as an interrupted run's); else it waits for them to end."""
    if not shared:
        with _plain_run_lock(name, wait, kind):
            yield
        return
    while True:
        with _shared_changed:
            group = _shared.get(name)
            if group is None:
                group = _shared[name] = {"f": None, "n": 0}
                break
            held = group["f"] is not None
        # join_if reads the code (a snapshot): never under the guard every presence and lock of this process takes
        if held and (join_if is None or join_if()):
            with _shared_changed:
                if _shared.get(name) is group and group["f"] is not None:
                    group["n"] += 1
                    break
                continue
        if not wait:
            raise Busy(name)
        with _shared_changed:
            if _shared.get(name) is group:
                _shared_changed.wait(0.5)
    if group["f"] is None:              # the first: take the file lock for all of them
        try:
            f = _take_run_lock(name, wait, kind)
        except BaseException:
            with _shared_changed:
                _shared.pop(name, None)
                _shared_changed.notify_all()
            raise
        with _shared_changed:
            group.update(f=f, n=1)
            _shared_changed.notify_all()
    try:
        yield
    finally:
        with _shared_changed:
            group["n"] -= 1
            last = group["n"] == 0
            if last:
                _shared.pop(name, None)
        if last:
            _give_run_lock(name, group["f"])
            with _shared_changed:
                _shared_changed.notify_all()


@contextmanager
def _plain_run_lock(name: str, wait: bool, kind: str = ""):
    f = _take_run_lock(name, wait, kind)
    try:
        yield
    finally:
        _give_run_lock(name, f)


def _take_run_lock(name: str, wait: bool, kind: str = ""):
    locks = SUP_DIR / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    while True:
        f = (locks / f"{name}.lock").open("a+")   # not "w": a failed attempt must not wipe the holder's info
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            f.close()
            raise Busy(name) from None
        if _replies_here.get(name) or not (_measuring_elsewhere(name)
                                           or alongside.elsewhere(name) and not alongside.preparing_here(name)
                                           or alongside.reserved_elsewhere(name)):
            break
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()
        if not wait:
            raise Busy(name)
        time.sleep(1)
    try:
        f.seek(0)
        f.truncate()
        f.write(f"{os.getpid()} {kind} {datetime.now():%H:%M}\n")
        f.flush()
        with _run_lock_guard:
            _run_locks[name] = kind
    except BaseException:
        _give_run_lock(name, f)
        raise
    return f


def _give_run_lock(name: str, f) -> None:
    with _run_lock_guard:
        _run_locks.pop(name, None)
        f.seek(0)
        f.truncate()   # no holder: the trial worker reads this line instead of trying the lock (trial.py)
        f.flush()
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def busy_with(name: str) -> str | None:
    """'sleep since 18:06' if another run holds the instance, else None."""
    if not is_busy(name):
        return None
    try:
        _, kind, since = (SUP_DIR / "locks" / f"{name}.lock").read_text().split()
        return f"{kind} since {since}"
    except (OSError, ValueError):
        return alongside.busy(name) or "a run"


def judge_ok() -> bool:
    from . import judge
    return judge.available()


def spawn_recover(name: str) -> None:
    """Write the journal entry for a finished conversation in the background — leaving is instant."""
    SUP_DIR.mkdir(exist_ok=True)
    out = (SUP_DIR / "recover.log").open("a")
    subprocess.Popen([PYTHON, "-E", "-s", "-m", "supervisor", "recover", name], cwd=PROJECT,
                     stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    log(f"{name}: background journal write-up started")


def model_server(name: str) -> str | None:
    """The model server the instance's calls go to ('127.0.0.1:8780', or a self-hosted one through the broker:
    'gpu-box.example:8080'), or None when it thinks with a cloud model. Two instances compete for the model only when
    both use the same server."""
    from . import planchannel, selfhosted
    cfg = instance_config(name)
    url = cfg.get("LLM_BASE_URL", "").strip()
    if planchannel.serves(cfg.get("LLM_MODEL")):
        return None
    if url == "broker" and selfhosted.serves(cfg.get("LLM_MODEL")):
        return selfhosted.host_port(cfg["LLM_MODEL"])
    return localmodel.server_of(url)


def sharing_model(name: str, others: list[str]) -> list[str]:
    """Those of `others` whose runs take the model `name` needs: the same model server. A cloud model is never
    shared — wisp on MiMo and kiln on Opus were asked to wrap up for every conversation with shaft, on Bonsai
    (2026-10-13), and an instance on a cloud model waits for nobody."""
    server = model_server(name)
    return [] if server is None else [n for n in others if model_server(n) == server]


def request_yield(names: list[str]) -> None:
    """Ask running autonomous cycles to wrap up at their next turn (flag inside each instance)."""
    for n in names:
        try:
            safe_write(INSTANCES / n, ".tmp/yield", datetime.now().isoformat(timespec="seconds"))
        except UnsafePath as e:
            log(f"{n}: could not ask it to yield: {e}")
            continue
        log(f"{n}: asked to yield the model (operator conversation)")


class Presence:
    """An open terminal conversation, registered for as long as it lasts. The file's lock is held by
    the conversation's process, so a crashed conversation stops counting at once."""

    def __init__(self, name: str, talk_id: str, kind: str = "talk", folder: str = "conversations"):
        self.path = SUP_DIR / folder / name / f"{talk_id}.{kind}"
        self.f = None
        self.reply_of = name if folder == "replying" else None

    def __enter__(self):
        # A conversation never opens while `shaft deploy` restarts the services (core.admitting: core.Restarting).
        with core.admitting() if self.path.parent.parent.name == "conversations" else nullcontext():
            return self._register()

    def _register(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            f = self.path.open("a+")
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                mine = os.stat(self.path).st_ino == os.fstat(f.fileno()).st_ino
            except FileNotFoundError:
                mine = False
            if mine:
                self.f = f
                if self.reply_of:
                    with _run_lock_guard:
                        _replies_here[self.reply_of] = _replies_here.get(self.reply_of, 0) + 1
                return self
            f.close()   # a cleaner removed it between our open and lock: register again

    def served(self) -> None:
        """This reply has the instance: it no longer waits for it (waiting_replies)."""
        try:
            self.f.write("served\n")
            self.f.flush()
        except (OSError, ValueError) as e:       # a full disk: a gate may stop for a reply that already runs
            log(f"{self.path.parent.name}: {self.path.name} not marked as served: {e}")

    def __exit__(self, *exc):
        if self.reply_of:
            with _run_lock_guard:
                if (left := _replies_here.get(self.reply_of, 0) - 1) > 0:
                    _replies_here[self.reply_of] = left
                else:
                    _replies_here.pop(self.reply_of, None)
        self.path.unlink(missing_ok=True)
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _held(folder: Path) -> dict[str, str]:
    """{stem: suffix} of the Presence files in `folder` whose process still holds them; stale ones are removed."""
    found: dict[str, str] = {}
    for p in sorted(folder.glob("*.*")) if folder.is_dir() else []:
        try:
            f = p.open("r")
        except FileNotFoundError:
            continue
        with f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                found[p.stem] = p.suffix[1:]
                continue
            try:   # nobody holds it: its conversation ended without cleaning up
                if os.stat(p).st_ino == os.fstat(f.fileno()).st_ino:
                    p.unlink()
            except FileNotFoundError:
                pass
            fcntl.flock(f, fcntl.LOCK_UN)
    return found


def replying(name: str) -> list[str]:
    """Replies to the operator that want the instance right now — waiting for it or writing (Reply). A running
    cycle pauses only for these, and resumes as soon as they are done, even while the conversation stays open
    ("pause only while replying")."""
    return sorted(_held(SUP_DIR / "replying" / name))


def waiting_replies(name: str) -> list[str]:
    """Those of replying() that do not have the instance yet: what a gate gives way to (gate.giving_way). A
    conversation had aloud waits only through its turns."""
    folder, out = SUP_DIR / "replying" / name, []
    for r in replying(name):
        try:
            if not r.startswith(f"{alongside.TALKING}-") and not (folder / f"{r}.reply").read_text():
                out.append(r)
        except OSError:                          # it has just ended
            pass
    return out


PREPARING_TYPED = "api-warm:typed:"      # busy_with: a typed reply is being prepared; it gives way to anything real


def reply_running(name: str) -> bool:
    """A queued or running reply, including the API run that may still be settling its changes. A preparation is not
    one: nobody waits for it, and it ends with the API."""
    by = busy_with(name) or ""
    return bool(replying(name)) or by.startswith("api") and not by.startswith(PREPARING_TYPED)


def Reply(name: str, kind: str) -> Presence:
    """Register one reply (terminal, API or Telegram) for as long as it waits for or holds the instance."""
    return Presence(name, f"{kind}-{os.getpid()}-{time.monotonic_ns()}", "reply", folder="replying")


def api_talks(name: str) -> list[dict]:
    """The instance's unwritten API talk records, even while the API is down."""
    try:
        talks = json.loads(API_TALKS.read_text()) if API_TALKS.exists() else {}
    except (OSError, ValueError):
        talks = {}
    return [t for t in talks.values() if t.get("model") == name and not t.get("written")]


def open_conversations(name: str) -> dict[str, str]:
    """{talk_id: 'talk' | 'api'} for the instance's conversations still going on: terminal talks whose
    client is running, and conversations the running API has not closed and written up yet. They are not
    written up while open; they no longer keep its cycles paused (replying does)."""
    found = _held(SUP_DIR / "conversations" / name)
    from .version import service
    if service("api", stale=False):   # the API decides when its conversations end — not this process's knob
        found.update((t["talk_id"], "api") for t in api_talks(name))
    return found


def is_busy(name: str) -> bool:
    try:
        with run_lock(name, wait=False):
            return False
    except Busy:
        return True


def _core(root: Path) -> str:
    """The core personality's traits (bullet lines) from every `## Core` block — captions and placeholders
    don't count. All blocks, not the first: a second Core block (wisp, 2026-10-13) held a core change the
    pace rule had refused, out of the rule's sight. A personality that is a link reads as none (_personality)."""
    return _core_of(_personality(root))


def _core_of(text: str) -> str:
    return "\n".join(l.strip() for block in CORE_RE.findall(text) for l in block.splitlines()
                     if l.lstrip().startswith(("- ", "* ")))


# The mind files the supervisor checks after every run, read without following a link anywhere (core.safe_read): what
# they hold is copied back into the instance's folder (a restored journal or core, journal.rejected-*.md) and the
# personality goes to a judge, so a link planted in their place would hand either any file the supervisor can read
# (Codex review B1, 2026-10-24). A link reads as no file.
JOURNAL, PERSONALITY = "memory/journal.md", "self/personality.md"


def _personality(root: Path) -> str:
    return safe_read(root, PERSONALITY, "", errors="replace")


def _core_is_empty(text: str) -> bool:
    return not text.strip()


def _no_secrets(root: Path, text: str) -> str:
    from . import redact
    try:
        return redact.scrub(text, redact.secret_values(root))[0]
    except Exception as e:                       # the journal is still put back
        log(f"{root.name}: secrets NOT looked for in its journal as it was — {type(e).__name__}: {e}")
        return text


def _only_redacted(after: str, before: str, clean: str) -> bool:
    """`after` continues `before`, each line as it was or as in `clean` (`before` without secrets): a look for secrets
    takes them out only from where it starts, so an older one may still be there."""
    now, was, redacted = after.split("\n"), before.split("\n"), clean.split("\n")
    last = len(was) - 1
    return (len(redacted) == len(was) <= len(now) and all(a in (b, c) for a, b, c in zip(now, was[:last], redacted))
            and now[last].startswith((was[last], redacted[last])))


def enforce_journal(root: Path, before: str) -> str | None:
    """The journal is append-only. Returns a note if it had to be repaired. A journal swapped for a link (or a folder,
    a pipe) is never read: it is moved aside as it is and the journal restored — reading through it copied the file it
    pointed to into the instance's journal.rejected-*.md (Codex review B1, 2026-10-24)."""
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    try:
        try:
            after = safe_read(root, JOURNAL, errors="replace")
        except FileNotFoundError:
            after = ""
        except UnsafePath:
            moved = set_aside(root, JOURNAL, f"journal.rejected-{stamp}")
            safe_write(root, JOURNAL, _no_secrets(root, before))
            return (f"My journal was replaced during this run by something that is not a file (a link, a folder), "
                    f"so the supervisor restored it without reading what was there, and moved that, unread, to "
                    f"{moved}.")
        if after.startswith(before):
            return None
        # A reply that ended beside this run may have taken a secret out of it since: no rewrite, and never put back.
        raw, before = before, _no_secrets(root, before)
        if _only_redacted(after, raw, before):
            return None
        rejected = f"memory/journal.rejected-{stamp}.md"
        safe_write(root, rejected, after)
        safe_write(root, JOURNAL, before)
    except (OSError, UnsafePath) as e:   # memory/ itself is a link: nothing in it is read or written
        return f"My journal could not be checked or restored ({type(e).__name__}: {e}): the supervisor follows no link."
    return (f"My journal was rewritten instead of appended to during this run, so the supervisor "
            f"restored it. The rewritten version is kept in {rejected}.")


def enforce_core(name: str, root: Path, before: str) -> str | None:
    """Core personality changes at most once per CORE_MIN_HOURS. Returns a note if refused."""
    after = _core(root)
    if after == before:
        return None
    stamp = SUP_DIR / f"core-changed-{name}"
    last = datetime.fromisoformat(stamp.read_text().strip()) if stamp.exists() else None
    if last and not _core_is_empty(before) and datetime.now() - last < timedelta(hours=CORE_MIN_HOURS):
        caption = "*(values and temperament — change rarely)*"
        text = re.sub(r"^#{1,6} Core[ \t]*$", "## Core", _personality(root), flags=re.M)
        block = f"## Core\n{caption}\n\n{before}\n\n"
        restored, count = CORE_RE.subn(lambda _: block, text, count=1)
        if not count:
            # The template puts Core after its title and introduction, before the other sections.
            heading = re.search(r"^## ", text, re.M)
            title = re.match(r"# [^\n]*(?:\n|$)", text)
            at = heading.start() if heading else title.end() if title else 0
            prefix = text[:at].rstrip()
            restored = (prefix + "\n\n" if prefix else "") + block + text[at:].lstrip("\n")
        first = CORE_RE.search(restored)
        tail = CORE_RE.sub("", restored[first.end():]) if first else ""   # no second Core block survives
        try:
            safe_write(root, PERSONALITY, (restored[:first.end()] + tail if first else restored).rstrip() + "\n")
        except UnsafePath as e:
            return (f"My core personality changed too soon, but it could not be restored ({e}): the supervisor "
                    "follows no link.")
        wait = last + timedelta(hours=CORE_MIN_HOURS)
        return (f"I changed my core personality only {(datetime.now() - last).total_seconds() / 3600:.0f} h "
                f"after the last core change; the core may change at most every {CORE_MIN_HOURS} h, so the "
                f"supervisor restored it. Earliest next core change: {wait:%Y-%m-%d %H:%M}.")
    stamp.write_text(datetime.now().isoformat(timespec="seconds"))
    log(f"{name}: core personality changed")
    return None


def _sleep_attempt(root: Path, run) -> tuple[int, dict, float]:
    """(exit code, this attempt's sleep episode on exit 1, seconds it took). The episode is the last sleep row stamped
    at or after the attempt began, read from its start day to today: by time, not by file offsets, which the
    end-of-run redaction may move (#104)."""
    began = datetime.now().replace(microsecond=0)
    started = time.monotonic()
    code = run()
    took = time.monotonic() - started
    if code != 1:
        return code, {}, took
    day = datetime.now().date()
    while day >= began.date():
        text = safe_read(root, f"memory/episodes/{day}.jsonl", "", errors="replace")
        for line in reversed(core.jsonl_lines(text)):
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict) and row.get("kind") == "sleep" and str(row.get("ts", "")) >= began.isoformat():
                return code, row, took
        day -= timedelta(days=1)
    return code, {}, took


def _sleep_repeat(episode: dict) -> str:
    """The call the repeat guard refused, logged right before the run ended with "repeating" (template agent.py)."""
    tools = episode.get("tools")
    call = tools[-1] if isinstance(tools, list) and tools else None
    if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
        return "an unrecorded tool call"
    args = call.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            args = None
    path = args.get("path") if isinstance(args, dict) else None
    detail = f"{call['tool'][:80]}({json.dumps(path[:240])})" if isinstance(path, str) else call["tool"][:80]
    return " ".join(detail.split())


def _run_sleep(name: str, root: Path, run) -> int:
    from .autonomy import SLEEP_AT

    night = (datetime.now() - timedelta(hours=SLEEP_AT[0], minutes=SLEEP_AT[1])).date()
    retry_title = f"Supervisor: sleep retry for {night}"
    code, episode, took = _sleep_attempt(root, run)
    if episode.get("ended_by") != "repeating":
        return code
    if took > SLEEP_TIMEOUT_S / 2:   # a retry gets the whole budget again: only when it fits in the night's
        log(f"{name}: sleep ended for repeating after {took:.0f}s; too late in the night to retry it")
        return code
    if any(entry.partition("\n")[0].endswith(f" — {retry_title}") for entry in core.journal_entries(root)):
        return code

    detail = _sleep_repeat(episode)
    journal_note(root, retry_title,
                 f"My sleep stopped because I repeated {detail}. This is the retry. Do not repeat that call. Keep "
                 "the work already recorded and continue from the next unfinished step.")
    log(f"{name}: retrying sleep once after repeating")
    try:
        code, retry, _ = _sleep_attempt(root, run)
    except RunRefused as e:
        code, retry = _refused(name, e), {}
    if code:
        log(f"{name}: sleep retry failed (exit {code})")
        again = f" (it repeated {_sleep_repeat(retry)})" if retry.get("ended_by") == "repeating" else ""
        journal_note(root, "Supervisor: sleep retry failed",
                     f"My sleep and its retry both ended before finishing{again}, exit {code}. In my next sleep, "
                     "start with the sleep steps these two did not finish: my files and tonight's sleep episodes "
                     "show what was done (they record tool calls, so check before skipping a step).")
        commit_state(name, "sleep retry failed", [], root=root, last_look=_scrub_mind(name, root, {}))
    return code


def run_agent(name: str, kind: str, agent_args: list[str], interactive: bool, wait_lock: bool = True,
              output: list[str] | None = None, driver=None, talk_id: str | None = None, shared: bool = False,
              model: dict | None = None) -> int:
    """Run the instance, retrying a sleep once if it stops for repeating. `model`: the operator's pick for this chat
    reply (chatmodel), instead of config.env's; gets "fallback" when a plan failed and another model answered.
    If `output` is given, the agent's stdout is captured into it.
    If `driver` is given, the agent runs in its own process group with pipes on stdin/stdout/stderr
    and driver(proc) talks to it; it returns when the run ends. `shared`: the API's reply, which may run beside its
    replies to other threads (run_lock)."""
    if not (PROJECT / ".git").exists():
        print(f"{PROJECT} is not a git repository; the supervisor needs one to record changes.", file=sys.stderr)
        return 2
    root = instance_root(name)
    held = _Held(name, kind, shared=shared)
    held.acquire(wait_lock)
    if kind in PAUSABLE and not interactive and not driver:
        held.along = alongside.Alongside(name, held, live=kind == "live")
    try:
        if held.along is not None:
            held.along.floor = _floor(root)
            held.along.enter()     # the operator is talking: the instance is his again before this cycle prepares
        run = partial(_run_begun, name, held, partial(_run, name, root, kind, agent_args, interactive, output, driver,
                                                      held=held, talk_id=talk_id, **({"model": model} if model else {})))
        return _run_sleep(name, root, run) if kind == "sleep" and not interactive and not driver else run()
    except RunRefused as e:
        return _refused(name, e)
    finally:
        try:
            if getattr(held, "unsettled", False):   # ended before its settle: the others no longer wait for it
                _leave_unsettled(name, root, held)
        finally:
            if held.along is not None:
                held.along.leave()
            held.release()
        if kind == "live":
            _second_judge_later()
            from . import work
            work.start(name)


def _second_judge_later() -> None:
    """The second judge grades the cycles its sample picked once the instance is free again — detached, so the
    wake that ran the cycle ends now and no message waits minutes for a second opinion."""
    if not any((SUP_DIR / "judgments" / "second-cases").glob("*.json")):
        return
    with (SUP_DIR / "second-judge.log").open("a") as out:
        subprocess.Popen([PYTHON, "-E", "-s", "-m", "supervisor", "judge", "second"], cwd=PROJECT,
                         stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)


PAUSABLE = ("live", "sleep", "reflect")   # autonomous runs a conversation pauses at once


class _NotBegun(Exception):
    """A reply to the operator needs the instance and this autonomous run was still preparing: it has been ended."""


def _asks_broker(root: Path) -> bool:
    """Whether the agent about to start in `root` asks the broker for its model's answers; unknown counts as no."""
    try:
        url = core.config_values(safe_read(root, "config.env")).get("LLM_BASE_URL", "")
    except (OSError, UnsafePath, ValueError):
        return False
    return url.strip("'") == "broker"


def _unbegun(proc, via_broker: bool, broker) -> bool:
    """Whether a run is still preparing: it has asked its broker for no model answer and no tool, so it has done
    nothing yet but read. Known only where the model is asked through the broker (`via_broker`); a run on a local
    model server works out of its sight and is paused the usual way."""
    return via_broker and broker.begun is False and proc.poll() is None


def _refreshes(root: Path, pid: int) -> bool:
    """Whether the run `pid` waits for a pause at its first step and rebuilds its prompt after it (pausing.install,
    #200): its preparation may then go on reading while a reply has the instance. Older code says only that it is
    pausable, and a run of it still preparing is started over after the reply instead."""
    try:
        return "refresh" in safe_read(root, f".tmp/pausable-{pid}", "").split()
    except (OSError, UnsafePath):
        return False


def _run_begun(name: str, held: _Held, run) -> int:
    """run(), started again from the beginning, with a launch of its own, each time a reply to the operator needs the
    instance before the run has begun. An agent acknowledges a pause only between its steps, and the preparation
    before the first one, half a minute on a quiet Mac, took 15 minutes on a busy one: a question waited all of them
    (2026-12-10). Nothing is lost but the reading, done again with the conversation in it. While the operator has the
    instance paused the run does not come back: `shaft kill` found nothing left to end. Only a run whose code cannot
    keep its preparation and refresh its prompt is started over (_refreshes): a live cycle of current code goes on
    reading while the reply has the instance (_pause, preparing; #200)."""
    while True:
        try:
            return run()
        except _NotBegun:
            t0 = time.monotonic()
            log(f"{name}: {held.kind} was still preparing — ended for a reply to the operator, it starts again after it")
            held.release()
            while replying(name):
                time.sleep(1)
            held.acquire(wait=True)
            if core.paused(name):
                log(f"{name}: {held.kind} does not start again: the instance is paused")
                return 130   # interrupted: a sleep that did not happen is no success
            log(f"{name}: {held.kind} starts again after {time.monotonic() - t0:.0f}s")


MEASURING = "measure"   # the holder's kind while the supervisor measures a finished cycle: it lends the instance to a
                        # reply (_YieldToReplies) and is never asked to yield — a yield flag left by a reply would
                        # end the next cycle at its first turn


def _floor(root: Path) -> dict:
    """The journal and core a cycle about to go beside a conversation starts from: read while no reply is changing them,
    as its snapshot is taken only when replies may be at work again."""
    return {"journal": safe_read(root, JOURNAL, "", errors="replace"), "core": _core(root)}


class _Held:
    """The instance's run lock as a handle a pausable run can give up during a conversation and take back."""

    def __init__(self, name: str, kind: str, shared: bool = False):
        self.name, self.kind, self.stack, self.shared = name, kind, None, shared
        self.unsettled = False      # a shared reply started and not settled yet (_unsettled)
        self.writes = None          # () -> the config lines it set, once its agent was launched (_leave_unsettled)
        self.along = None           # a live cycle's going on beside a conversation (alongside.Alongside)

    def acquire(self, wait: bool) -> None:
        stack = ExitStack()
        stack.enter_context(run_lock(self.name, wait=wait, kind=self.kind, shared=self.shared,
                                     join_if=lambda: _may_join(self.name, instance_root(self.name))))
        self.stack = stack

    def relabel(self, kind: str) -> None:
        """Say what the held run is doing now (busy_with: 'measure since 14:02' rather than the cycle it measures);
        a lock taken back later carries the new kind too."""
        self.kind = kind
        if not self.stack:
            return
        with _run_lock_guard:
            _run_locks[self.name] = kind
            with (SUP_DIR / "locks" / f"{self.name}.lock").open("r+") as f:
                f.seek(0)      # written over, then cut: a reader never sees it empty (busy_with: "a run")
                f.write(f"{os.getpid()} {kind} {datetime.now():%H:%M}\n")
                f.truncate()

    def release(self) -> None:
        if self.stack:
            self.stack.close()
            self.stack = None


CONTROL = re.compile(r"^(pause|paused|pausable|deadline|notes)-(\d+)(?:\.jsonl)?$")


def _clean_tmp(root: Path) -> None:
    """Remove pause/deadline and status files of runs that are gone — never a live run's: the
    conversation's write-up once deleted a paused cycle's pause file and resumed it while the instance was
    still the conversation's (2026-10-13)."""
    for entry in list_beneath(root, ".tmp"):   # nothing reached through a link is listed, read or removed
        m = CONTROL.match(entry)
        if m and not _pid_alive(int(m.group(2))):
            unlink_beneath(root, f".tmp/{entry}")
    for status in (".tmp/activity.json", ".tmp/cycle.json"):
        try:
            act = safe_read(root, status, "")
            if act and not _pid_alive(int(json.loads(act).get("pid", 0))):
                unlink_beneath(root, status)
        except (OSError, ValueError, AttributeError, TypeError, OverflowError, RecursionError):
            unlink_beneath(root, status)
    if not alongside.active(root.name):          # left by a supervisor that crashed
        unlink_beneath(root, ".tmp/beside")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _acked_at(ack: Path) -> float | None:
    """When the run acknowledged its pause, on the monotonic clock; None if it has not."""
    try:
        return time.monotonic() - max(0.0, time.time() - ack.stat().st_mtime)
    except OSError:
        return None


PAUSE_POLL_S = 0.25  # how often a cycle looks whether a reply wants the instance: the operator waits for it
PAUSE_ACK_S = 300   # how long a paused run's current tool may take to finish before the pause is given up


def _pause(name: str, root: Path, kind: str, proc, held: _Held, run: dict, broker, until: float | None = None,
           preparing: bool = False) -> float:
    """A reply to the operator needs this instance during its autonomous run ("its background
    cycle should be immediately paused", and later "pause only while replying"): signal it — a model call in flight is cut off, freeing the
    model; a tool in progress finishes first — settle what it did so far, give the instance to the conversation,
    and take it back when the conversation ends. Returns the seconds it was paused. A run that does not acknowledge
    within PAUSE_ACK_S, or by `until` (its budget's end, monotonic), is asked to wrap up instead, once (review B13: the
    wait had no deadline, and a run stuck before its acknowledgement held the reply, and its own budget, forever).

    `preparing` (#200): the run has asked its broker for nothing yet, and its code waits for the pause before its first
    model call and rebuilds its prompt after it (_refreshes). Its preparation only reads, and took 15 minutes on a busy
    Mac: the reply has the instance at once, without waiting for an acknowledgement, while the preparation goes on;
    the run waits at its first step until the reply is over, then starts with the conversation in its prompt. Before
    this, the run was ended and started again from nothing after each reply, and a lively chat kept a promised cycle
    from ever starting (2026-12-11: 24 restarts in a day, one preparation of 18 minutes thrown away). Its budget
    moves by the time it waited, not by the reply's whole length."""
    t0 = time.monotonic()
    pid = proc.pid
    marker = root / ".tmp" / f"pausable-{pid}"
    if not marker.is_file() or run.get("pause_given_up"):
        # Its code does not handle the signal (SIGUSR1 would kill it), or it did not acknowledge a pause in time: ask it
        # to wrap up instead, once.
        if not run.get("asked_to_yield"):
            request_yield([name])
            run["asked_to_yield"] = True
        return 0.0
    safe_write(root, f".tmp/pause-{pid}", datetime.now().isoformat(timespec="seconds"))
    try:
        os.kill(proc.pid, signal.SIGUSR1)
    except ProcessLookupError:
        pass
    ack = root / ".tmp" / f"paused-{pid}"
    give_up = min(t0 + PAUSE_ACK_S, until) if until is not None else t0 + PAUSE_ACK_S
    while not preparing and not ack.exists():
        if proc.poll() is not None:   # it ended on its own meanwhile
            unlink_beneath(root, f".tmp/pause-{pid}")
            return 0.0
        if time.monotonic() >= give_up:   # it resumes at once if it acknowledges later: no pause file is left
            unlink_beneath(root, f".tmp/pause-{pid}")
            run["pause_given_up"] = True
            log(f"{name}: {kind} did not acknowledge its pause within {time.monotonic() - t0:.0f}s — asked to wrap "
                f"up instead; the reply to the operator waits for it")
            return _pause(name, root, kind, proc, held, run, broker)
        time.sleep(0.05)
    acked = time.monotonic()
    log(f"{name}: {kind} still preparing, goes on reading — a reply to the operator has the instance; it waits for "
        "the reply before its first model call" if preparing else
        f"{name}: {kind} paused — a reply to the operator needs the instance")
    if not preparing:
        _end_calls(name, root, broker)               # one it no longer waited for would write under the reply
    from . import ledger_mirror
    with core.timed_phases(f"{name}: settling the paused {kind} before the reply"):
        try:      # from its own commit on, until it ends: its episode, its promises' source, is not written yet (#21)
            with core.timed_phase("ledger hold"):
                hold = ledger_mirror.holding(name)
                hold.__enter__()
        except OSError as e:
            hold = None
            log(f"{name}: commitments copy not held for the pause: {e}")
        try:   # the operator waits for this: a gate in it reads the shared tests' record, never runs them (#243 hold)
            with gate.shared_deferred():
                _settle(name, root, kind, run["before"], broker.handoffs[run["seen"]:],
                        broker.config_writes[run["cseen"]:])
        except BaseException:
            if hold is not None:
                hold.__exit__(None, None, None)
            raise
    _pause_took(name, kind, acked - t0, time.monotonic() - acked, preparing)
    beside = False
    try:
        if held.along is not None:
            held.along.reserve()
        held.release()
        while replying(name):
            if held.along is not None and alongside.between_turns(name):   # he began to talk aloud meanwhile (#419), and
                held.along.floor = _floor(root)                            # no reply is left with changes to settle
                if held.along.enter(root):
                    beside = True
                    break
            time.sleep(1)
        if not beside:
            held.acquire(wait=True)
        # a preparing run waits only from its acknowledgement on, as the agent wrote it, not as late as it was seen
        waited_from = _acked_at(ack) if preparing else t0
    finally:
        if held.along is not None:
            held.along.unreserve()
        if hold is not None:
            hold.__exit__(None, None, None)
    if preparing and core.paused(name):   # the operator paused the instance meanwhile: it does not start (#200)
        raise _NotBegun
    if beside:
        held.along.hold_ledger()
    # The conversation's changes are not mine.
    approved = _reconcile(name, root, **({"settle": False} if beside else {}))
    run["before"] = {**_snapshot(root, approved), **(held.along.floor if beside else {})}
    if held.along is not None:
        held.along.started_from(run["before"])
    run["seen"], run["cseen"] = len(broker.handoffs), len(broker.config_writes)
    paused = time.monotonic() - waited_from if waited_from is not None else 0.0
    if run.get("deadline"):
        run["deadline"] += paused
        safe_write(root, f".tmp/deadline-{pid}", f"{run['deadline']:.0f}")   # the paused time is not taken from it
    unlink_beneath(root, f".tmp/pause-{pid}")
    log(f"{name}: {kind} resumed after {paused:.0f}s" if not preparing else
        f"{name}: {kind} has the instance back after {time.monotonic() - t0:.0f}s, having waited {paused:.0f}s of it "
        "before its first model call")
    return paused


PAUSE_TIMINGS = "pause_timings.jsonl"   # one row per cycle paused for a reply: what the operator waited for


def _pause_took(name: str, kind: str, stop_s: float, settle_s: float, preparing: bool) -> None:
    """Keep what a pause cost: until the run stopped (the tool it was in), and until its work so far was settled. Never
    costs the pause."""
    try:
        with (SUP_DIR / PAUSE_TIMINGS).open("a") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "instance": name, "kind": kind,
                                "stop_s": round(stop_s, 2), "settle_s": round(settle_s, 2), "preparing": preparing}) + "\n")
    except OSError as e:
        log(f"{name}: {PAUSE_TIMINGS} not written ({e})")


class _YieldToReplies:
    """While the supervisor measures a finished cycle (judges, stats, surprise ledger), a reply to the operator gets
    the instance as soon as it asks: those steps read the instance and write the supervisor's records, and they ran
    for minutes holding it — 23 on 2026-12-02 under load, while a question waited six of them unanswered. A watcher
    started once the judges have read the cycle, gives the run lock up the moment a reply registers (as a pause
    does), locking a marker only a reply gets past (run_lock); take_back() waits for the replies to end and
    takes it back before anything that changes the instance (check_probation, the scrub, the commit)."""

    POLL_S = 0.5
    # Left to the reply: what the steps after start() write to the instance (self/stats.md, self/calibration.json,
    # an unrecorded-order note in inbox/) may land in the reply's commit instead of the measurement's. Same files,
    # same content, another label in the mind store.

    def __init__(self, name: str, kind: str, held: _Held | None):
        self.name, self.kind, self.held = name, kind, held
        self.mu, self.stop = threading.Lock(), threading.Event()
        self.given_at: float | None = None
        self.thread = self.marker = None
        self.along = held.along if held is not None else None
        self.away = False          # it ended while the operator still talks: what changes code waits for the next cycle

    def __enter__(self):
        return self

    def start(self) -> None:
        """From here on a reply may have the instance: after the judges built their cases from the cycle's files, so
        a reply never changes the evidence its cycle is graded on (Codex review, 2026-12-02)."""
        if self.thread is None and not self.stop.is_set() and self.held is not None and self.held.stack is not None:
            thread = threading.Thread(target=self._watch, name=f"yield-{self.name}", daemon=True)
            thread.start()
            self.thread = thread             # only one that runs: take_back joins it

    def lent(self) -> None:
        """Start as already lent: the cycle worked beside a conversation, which has the instance (_hand_over)."""
        self._lend()
        self.given_at = time.monotonic()

    def drop(self) -> None:
        """Nothing is measured after all: what was lent stays with the replies."""
        self.given_at = None
        self._unlend()

    def _lend(self) -> None:
        """Lock the marker for as long as the instance is lent (run_lock: _measuring_elsewhere)."""
        path = SUP_DIR / "locks" / f"{self.name}.measuring"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.marker = path.open("a+")
        fcntl.flock(self.marker, fcntl.LOCK_EX)
        self.marker.seek(0)
        self.marker.truncate()
        self.marker.write(f"{os.getpid()} {self.kind} {datetime.now():%H:%M}\n")
        self.marker.flush()
        with _run_lock_guard:
            _measuring_here.add(self.name)

    def _unlend(self) -> None:
        with _run_lock_guard:
            _measuring_here.discard(self.name)
        if self.marker is not None:
            fcntl.flock(self.marker, fcntl.LOCK_UN)
            self.marker.close()
            self.marker = None

    def _watch(self) -> None:
        while not self.stop.wait(self.POLL_S):
            try:
                wanted = bool(replying(self.name))
            except OSError:
                continue
            if wanted:
                with self.mu:
                    if self.stop.is_set() or self.given_at is not None:
                        return
                    self._lend()                     # only a reply may take it now
                    self.held.release()
                    self.given_at = time.monotonic()
                log(f"{self.name}: {self.kind} measurement gave the instance to a reply to the operator")
                return

    def take_back(self) -> None:
        """Idempotent. Stops the watcher; if it gave the instance away, waits for the replies, then takes it back. Not
        for a conversation aloud (#419): the measurement then ends without it (`away`), so that the next cycle may start."""
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
            self.thread = None
        with self.mu:
            given, self.given_at = self.given_at, None
        if given is None:
            return
        while replying(self.name):
            if self.along is not None and self.along.live and alongside.talking(self.name):
                self.away = True
                self._unlend()
                return
            time.sleep(1)
        try:
            self.held.acquire(wait=True)
        finally:
            self._unlend()
        log(f"{self.name}: {self.kind} measurement took the instance back after {time.monotonic() - given:.0f}s")

    def __exit__(self, *exc) -> None:
        self.take_back()


_READ = object()


def _snapshot(root: Path, code=_READ) -> dict:
    """What a run starts from. `code`: the code _reconcile verified as approved, taken as the baseline as it is — read
    again here, a write landing between that check and this read became the run's baseline, never gated."""
    pers = _personality(root)
    if code is _READ:
        try:
            code = gate.snapshot(root)
        except TreeTooBig as e:   # never an empty snapshot: the run's code is then not checked, nor kept (_settle)
            log(f"{root.name}: code snapshot NOT taken: {e}")
            code = None
    from . import redact
    return {"code": code, "journal": safe_read(root, JOURNAL, "", errors="replace"), "personality": pers,
            "core": _core_of(pers), "started": datetime.now(), "marks": redact.marks(root)}


UNREAD_STORE_DAYS = 3      # how far back secrets are looked for when the mind's last commit cannot be read


def _scrub_mind(name: str, root: Path, before: dict):
    """Secret values and credential fields out of what the run wrote to its mind, before it is committed (#104), out of
    what replies left to this commit, and out of all that no commit holds yet: a run that crashed left it. A failure is logged, never the run's end. Returns the last look
    commit_state takes with the mind's write lock held, at what changed since: another run may be writing too."""
    from . import mind, redact
    since, marks = before.get("started") or datetime.now(), before.get("marks")
    try:
        at, sizes = mind.committed(name, [JOURNAL, "memory/episodes"]) or (datetime(2000, 1, 1), {})
        since, marks = min(since, at), {p: min(n, (marks or {}).get(p, n)) for p, n in sizes.items()}
    except Exception as e:      # then the journal is read whole, with the episodes and messages of the last few days:
        since, marks = min(since, datetime.now() - timedelta(days=UNREAD_STORE_DAYS)), {}     # all of them takes minutes
        log(f"{name}: what its mind's last commit holds could not be read — {type(e).__name__}: {e}")
    beside = alongside.elsewhere(name)           # before the records are listed: it may be writing its own now
    if (cycle := alongside.baseline(name)) is not None:      # what the cycle beside it wrote is committed with this
        since = min(since, cycle[0])
        marks = {p: min(n, cycle[1][p]) for p, n in (marks or {}).items() if p in cycle[1]}
    try:
        left = alongside.unscrubbed(name)
        for _, at, sizes in left:
            if at is None:                       # unreadable: `since` is no later than the last commit already
                continue
            since = min(since, at)
            marks = {p: min(n, sizes[p]) for p, n in (marks or {}).items() if p in sizes}
    except Exception as e:
        left = []
        log(f"{name}: what replies left to scrub could not be read — {type(e).__name__}: {e}")
    seen: dict = {}

    def look() -> bool:
        try:
            redact.scrub_mind(name, root, since, marks, seen)
            return True
        except Exception as e:
            log(f"{name}: secrets NOT scrubbed from its mind files — {type(e).__name__}: {e}")
            return False
    if look() and not beside:                    # a cycle beside it writes on: its own settle looks again, or who finds it dead
        for path, _, _ in left:
            path.unlink(missing_ok=True)
    return look


def _uncommitted_code(root: Path) -> dict[str, bytes | None]:
    """The code (gate.CODE_PATHS) that differs from the instance's last commit, as git sees it: {path: its committed
    bytes, or None where the commit has no such file}. Left out: what the gate never snapshots (__pycache__,
    .DS_Store) and a path committed as anything but a plain file. Read through git_wt (the worktree's own .git is
    the instance's to forge), in bytes: a file name that is not UTF-8 must not hide a change."""
    def run(*args: str) -> list[str]:
        out = git_wt(root, "--no-optional-locks", *args, text=False).stdout
        return [os.fsdecode(e) for e in out.split(b"\0") if e]
    dirty = sorted({e[3:] for e in run("status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--",
                                       *gate.CODE_PATHS)})
    dirty = [p for p in dirty if "__pycache__" not in Path(p).parts and Path(p).name != ".DS_Store"]
    if not dirty:
        return {}
    committed = {}
    for entry in run("ls-tree", "-r", "-z", "HEAD", "--", *gate.CODE_PATHS):
        meta, _, path = entry.partition("\t")
        committed[path] = meta.split()                     # mode, type, object
    out: dict[str, bytes | None] = {}
    for path in dirty:
        if path not in committed:
            out[path] = None
        elif committed[path][0] in ("100644", "100755"):
            out[path] = git_wt(root, "cat-file", "blob", committed[path][2], text=False).stdout
    return out


class RunRefused(Exception):
    """A run must not start: its code cannot be checked against the approved code. Logged as "run refused" (an alert
    on the panel) and given back as exit REFUSED."""


REFUSED = 75   # EX_TEMPFAIL: the run did not start; nothing was changed
refusal_reason = ContextVar("refusal_reason", default="")
REFUSAL_RETRY = timedelta(minutes=2)
IN_PROGRESS = ("MERGE_HEAD", "rebase-apply", "rebase-merge", "CHERRY_PICK_HEAD", "REVERT_HEAD")


def _in_progress(root: Path) -> str | None:
    """A merge, rebase, cherry-pick or revert under way in the instance's worktree (the operator's, by hand): its
    state files in the worktree's git dir, located through git_wt — never through the worktree's own .git."""
    paths = git_wt(root, "rev-parse", *[a for n in IN_PROGRESS for a in ("--git-path", n)]).stdout.splitlines()
    if len(paths) != len(IN_PROGRESS) or not all(os.path.isabs(p) for p in paths):
        raise RunRefused(f"cannot tell whether a merge is in progress in {root}: git said {paths!r}")
    return next((n for n, p in zip(IN_PROGRESS, paths) if os.path.lexists(p)), None)


def _may_join(name: str, root: Path) -> bool:
    """Whether a reply may join the replies running: always beside a cycle, whose settle checks the code (alongside.py)."""
    return alongside.active(name) or _code_clean(name, root)


def _code_clean(name: str, root: Path) -> bool:
    """Whether the instance's code is its approved code now: nothing a running reply wrote is waiting to be settled.
    Only then does another reply join the ones running (run_lock shared): its start (_reconcile) would settle their
    edits as an interrupted run's, and put them back under them if the tests failed. Read-only; unsure is no."""
    from . import baseline, gate_held
    try:
        if _in_progress(root):
            return False
        now = gate.snapshot(root)
        if gate.refused(now):
            return False
        restore = baseline.unapproved(name, root, now)
        if restore is None:
            restore = _uncommitted_code(root)
        held = gate_held.held_on_code(name, now)
        return not any(p not in held for p in restore)
    except Exception:
        return False


def _reconcile(name: str, root: Path, settle: bool = True) -> dict:
    """Settle code an earlier run left unsettled, before a new run takes its baseline: a run that died before
    _settle (the supervisor killed, the Mac shut down, an exception) left its edits on disk, and the next run's
    snapshot took them as its starting point, so they were never gated (B8, review of 2026-10-24). Whatever code
    is not the approved code (baseline.py: the last commit, plus what the gate passed that git does not hold —
    ignored and untracked files included, which `git status` never showed: Codex on e77d5e5) is checked now as that
    run's would have been: kept if the tests pass; put back as approved if they fail, the rejected bytes kept in
    .supervisor/rejected/ first. Before an instance's first record, git's view is the approved code. config.env and
    drive.md are not code (the operator's: _commit_outside_config, _commit_outside_drive). Nothing is guessed:
    a merge or rebase in progress (the operator's work), or code that cannot be compared, refuses the run
    (RunRefused) — it failed open until Codex's review. Returns the code it verified as approved: the caller's run
    starts from exactly that (_snapshot), so a write landing after this check is the run's change, and gated."""
    from . import baseline

    def unapproved() -> tuple[dict, dict]:
        try:
            if (what := _in_progress(root)):
                raise RunRefused(f"a git {what} is in progress in its worktree; finish or abort it "
                                 f"(git -C {root} status) and the next run checks the code")
            now = gate.snapshot(root)
            restore = baseline.unapproved(name, root, now)
            if restore is None:                                # no record yet: the first run after the upgrade
                restore = _uncommitted_code(root)
            for p in gate.refused(now):                        # never approved code: a link, a hard link, a pipe
                restore.setdefault(p, None)                    # the approved file it stands in for comes back
            from . import gate_held                            # #243: a change held on the code is where a run
            held = gate_held.held_on_code(name, now)           # starts, unapproved until its re-gate settles it
            restore = {p: b for p, b in restore.items() if p not in held}
        except RunRefused:
            raise
        except TreeTooBig as e:                                # never an empty or partial answer (core.Budget)
            raise RunRefused(f"its code is too big to check against its approved code ({e}; the bounds are "
                             "SHAFT_SNAPSHOT_MAX_MB, SHAFT_TREE_MAX_FILES, SHAFT_TREE_MAX_DEPTH)") from None
        except (baseline.BaselineError, subprocess.CalledProcessError, OSError, ValueError, UnsafePath,
                SystemExit) as e:
            why = err_text(e) or f"{type(e).__name__}: {e}"
            raise RunRefused(f"its code could not be compared with its approved code: {why}") from None
        base = {p: b for p, b in now.items() if p not in restore}
        base.update({p: b for p, b in restore.items() if b is not None})
        return now, base

    now, base = unapproved()
    touched = gate.changed(base, now)
    if not touched:
        return now
    if not settle:
        # Another reply of the instance is running (run_lock shared): what differs may be its edit in progress. It is
        # neither gated nor put back under it: this run starts from the approved code, and the last reply to settle
        # gates the whole difference (_settle defer_code).
        return base
    log(f"{name}: code is not the approved code before a run (an earlier run ended unsettled): gating {touched}")
    journal_note(root, "Supervisor: unchecked code from an earlier run",
                 "When this run started, my code was not the code the supervisor last approved, in "
                 + ", ".join(touched) + ": an earlier run ended before the supervisor could check it (or it was "
                 "edited from outside). It was checked now, as every run's changes are: kept if the tests pass, put "
                 "back as last approved if they fail (the rejected files are kept for the operator).")
    rejected = SUP_DIR / "rejected" / f"{name}-{datetime.now():%Y%m%d-%H%M%S-%f}"
    _settle(name, root, "interrupted", _snapshot(root, base), [], rejected_to=rejected)
    now, base = unapproved()                                   # settled: the code is now the approved code, or
    if (left := gate.changed(base, now)):                      # something is writing it as it is checked
        raise RunRefused(f"its code is still not the approved code after it was settled: {', '.join(left)}")
    return now


def _refused(name: str, e: RunRefused) -> int:
    """Say it where the operator looks: the supervisor log (the panel shows its "refused" lines as alerts), stderr."""
    refusal_reason.set(str(e))
    log(f"{name}: run refused — {e}")
    print(f"{name}: run refused — {e}", file=sys.stderr)
    return REFUSED


def _launch(name: str, root: Path, kind: str, agent_args: list[str], budget: int | None, approved: dict | None = None,
            talk_id: str | None = None, shared: bool = False, model: dict | None = None):
    """Start the broker and launch from _reconcile's approved bytes (#86), keeping root as cwd and mind.
    Return (broker, command, environment); the caller removes SHAFT_CODE_ROOT after the agent ends. `shared`: a reply
    that may run beside another (run_lock shared) gets a sandbox profile of its own: sandbox-exec reads it at exec,
    and the other's launch rewrote the instance's one profile with its own broker's ports. `model`: the operator's pick
    for this reply (chatmodel), in the environment, which the agent's config puts before config.env."""
    picked = {}
    if model:
        from . import chatmodel
        try:
            picked = chatmodel.env(name, model)
        except chatmodel.Refused as e:
            raise RunRefused(str(e)) from None
    try:                                         # before the wait for a model; the broker reads them again after it
        core.tool_access(name)
    except core.ToolSettingsError as e:
        raise RunRefused(str(e)) from None
    if localmodel.is_service(picked.get("LLM_BASE_URL") or instance_config(name).get("LLM_BASE_URL", "")):
        localmodel.ensure(f"{name}'s {kind}")   # it runs only while used (localmodel.py)
    try:
        credentials = secrets_env()
    except OSError as e:
        raise RunRefused(f"the supervisor's credentials cannot be read: {err_text(e)}") from None
    broker = Broker(name, PROJECT, credentials, SUP_DIR / "broker.log", max_calls=BROKER_MAX_CALLS)
    check_settings(broker)
    broker.reply_in(talk_id)
    broker.run_kind = kind
    broker.run_started = datetime.now().isoformat(timespec="seconds")
    broker.start()
    SUP_DIR.mkdir(exist_ok=True)
    rebuild_env(name, root, broker)
    extra = {**picked, **({"SHAFT_DEADLINE": f"{time.time() + budget - 60:.0f}"} if budget else {})}
    from .autonomy import describe_schedule
    extra["SHAFT_SCHEDULE"] = describe_schedule(name)
    extra["SHAFT_RUN_STARTED"] = broker.run_started   # the episode carries it: its consults are matched to it exactly
    # A quiet conversation survives an API replacement; a run launched in that gap must not write it up.
    talks = list(open_conversations(name))
    cutoff = time.time() - core.IDLE_MINUTES * 60
    talks.extend(t["talk_id"] for t in api_talks(name) if max(t.get("last", 0), t.get("ended", 0)) >= cutoff)
    extra["SHAFT_OPEN_TALKS"] = ",".join(dict.fromkeys(talks))
    tree = None
    try:
        if approved is None:
            raise RunRefused("no approved code for the launch")
        try:
            tree = protected.make(approved, SUP_DIR / "protected" / name, name, instance=root)
        except (OSError, TreeTooBig, ValueError) as e:
            raise RunRefused(f"could not protect its approved code: {e}") from None
        extra["SHAFT_CODE_ROOT"] = str(tree)
        profile = SUP_DIR / (f"{name}-reply-{threading.get_ident()}.sb" if shared else f"{name}.sb")
        cmd, env = agent_command(root, broker, agent_args, profile, LLM_PORTS, extra)
    except BaseException:
        try:
            broker.stop()
        finally:
            if tree is not None:
                protected.remove(tree)
        raise
    return broker, cmd, env


def _note_fallback(model: dict | None, broker) -> None:
    """The plan picked for this reply failed and its fallback answered: said on the pick, so the chat shows it."""
    from . import planchannel
    from .core import NO_FALLBACK
    if (model and getattr(broker, "channel_down", None) and planchannel.serves(model["model"])
            and not isinstance(getattr(broker, "plan_wait_failure", None), tuple)):
        if (other := planchannel.fallback_model(model["model"])) and other != NO_FALLBACK:
            model["fallback"] = other


def rebuild_env(name: str, root: Path, broker: Broker) -> None:
    """A Python environment the instance declared (.python-version, requirements.txt) but no longer has — a new
    machine, a wiped folder — is rebuilt before it starts, exactly as its own `run` would do it: same sandbox, same
    proxy. A failure is logged and noted for the instance, never fatal: it can repair the environment itself."""
    from . import pyenv
    if not pyenv.needs_rebuild(root):
        return
    try:
        out = broker._run(pyenv.rebuild_command(root), timeout_s=300)
    except Exception as e:
        out = f"{type(e).__name__}: {e}"
    ok = out.startswith("exit 0")
    log(f"{name}: Python environment {'rebuilt' if ok else 'NOT rebuilt'} from its declaration — {out.splitlines()[0]}")
    if not ok:
        journal_note(root, "My Python environment could not be rebuilt", f"`{pyenv.rebuild_command(root)}` failed:\n\n"
                     f"```\n{out[-2000:]}\n```\n\nRepair it with `run` (uv), or fix .python-version / requirements.txt.")


def check_settings(broker: Broker) -> None:
    """Asked before anything starts with this broker: settings that cannot be read are never taken for none, which is
    every tool switched on."""
    if broker.unreadable:
        raise RunRefused(broker.unreadable)


def agent_command(root: Path, broker: Broker, agent_args: list[str], profile: Path, llm_ports: list[int],
                  extra: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The sandboxed command and environment for the agent in `root`, talking to `broker` (already started):
    it may write only in `root` and reach only the model ports, the embedding service, its broker and its egress
    proxy (the public internet); it may read the operator's shared folders if the broker carries any, and change those shared for writing (shaft share),
    is told which of the operator's mail labels, calendars, Drive and Google Chat accounts its broker serves it (SHAFT_MAIL,
    shaft mail; SHAFT_CALENDAR, shaft calendar; SHAFT_GDRIVE, shaft gdrive; SHAFT_GCHAT, shaft gchat; its Signal and
    WhatsApp conversations: SHAFT_MESSENGER, shaft messenger), whether its model sees images (SHAFT_VISION),
    and the instance's Python environment when `root` is a copy (trial replay). SHAFT_CODE_ROOT in `extra`
    redirects live launches to their protected code; replay callers already own a copy and leave it unset."""
    check_settings(broker)
    ports = list(llm_ports) + [EMBED_PORT, broker.port, broker.egress.port]
    profile.write_text(sandbox.profile(root, HOME, ports, shared=broker.shared, env_root=broker.env_root,
                                       writable=broker.shared_write if broker.shared else ()))
    safe_mkdir(root, ".tmp")
    try:
        stage_docs(root)
    except (OSError, UnsafePath) as e:   # not fatal: the instance finds no docs and says so (its skill tells it to)
        log(f"{root.name}: {DOCS_COPY}/ NOT refreshed: {type(e).__name__}: {e}")
    cmd = sandbox.wrap(profile, [PYTHON, "-E", "-s", "-m", "shaft", *agent_args])
    if (code := extra.get("SHAFT_CODE_ROOT")):
        with profile.open("a") as f:
            f.write(sandbox.protected_code(Path(code), HOME))
        # #86: -I excludes cwd and Python environment overrides. Only the approved tree supplies shaft;
        # cwd and SHAFT_ROOT remain the instance's mind and working edits. Trial replays use their own copies.
        cmd = sandbox.wrap(profile, [PYTHON, "-I", "-c",
                           "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                           "runpy.run_module('shaft', run_name='__main__', alter_sys=True)", code, *agent_args])
    env = sandbox.agent_env(os.environ, SHAFT_ROOT=str(root), TMPDIR=str(root / ".tmp"),
                            SHAFT_BROKER_URL=f"http://127.0.0.1:{broker.port}", SHAFT_BROKER_TOKEN=broker.token,
                            SHAFT_EMBED_URL=f"http://127.0.0.1:{EMBED_PORT}/v1/embeddings",
                            **(broker.shared_vars() if broker.shared else {}),
                            **({"SHAFT_GDRIVE": granted} if (granted := broker.gdrive_env()) else {}),
                            **({"SHAFT_GCHAT": granted} if (granted := broker.gchat_env()) else {}),
                            **({"SHAFT_MESSENGER": granted} if (granted := broker.messenger_env()) else {}),
                            **({"SHAFT_MAIL": granted} if (granted := broker.mail_env()) else {}),
                            **({"SHAFT_CALENDAR": granted} if (granted := broker.calendar_env()) else {}),
                            **({"SHAFT_VISION": "1"} if _sees_images(root, extra) else {}),
                            **broker.sandbox_env(), **extra)
    return cmd, env


# What the instance reads to tell the operator how to set SHAFT up: how to use it, not how it was built.
DOCS_SOURCES = ("README.md", "docs/*.md")


def stage_docs(root: Path, project: Path = PROJECT) -> None:
    """SHAFT's own docs, copied fresh into the instance's shaft-docs/ at every start (the operator, 2026-10-20: an
    instance should read the docs and tell him how to configure SHAFT; skills/helping-the-operator-configure.md). Its
    code reads only its own folder, so the docs come to it; a changed, renamed or deleted doc is current there from
    its next start. Its sandbox reads the folder and never writes it (sandbox._no_docs_writes); it is never committed
    or snapshotted (core.DOCS_COPY). Nothing in the folder is followed: a link or anything else that is not one of
    the docs is removed, and every write opens each component without following a link (safe_write_bytes)."""
    import shutil
    docs = {p.name: p.read_bytes() for pattern in DOCS_SOURCES for p in sorted(project.glob(pattern)) if p.is_file()}
    folder = root / DOCS_COPY
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        folder.unlink()   # the link itself, never its target
    safe_mkdir(root, DOCS_COPY)
    for entry in folder.iterdir():
        if entry.name in docs and entry.is_file() and not entry.is_symlink():
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    for name, data in docs.items():
        here = folder / name
        if not (here.is_file() and here.read_bytes() == data):   # unchanged docs are left alone
            safe_write_bytes(root, f"{DOCS_COPY}/{name}", data)


def _sees_images(root: Path, extra: dict[str, str] | None = None) -> bool:
    """Whether the effective model accepts images: a replay override wins over config.env; unknown counts as no."""
    from . import vision
    from .core import config_values
    if extra is not None and "LLM_MODEL" in extra:
        return vision.sees_images_or_no(extra["LLM_MODEL"])
    try:
        model = config_values(safe_read(root, "config.env")).get("LLM_MODEL")
    except (OSError, UnsafePath, ValueError):
        return False
    return vision.sees_images_or_no(model)


def _tee(stream, echo, keep: list[str]):
    """Copy a child's stream to `echo` (if any) as it arrives, keeping the last ~4 KB in `keep`
    (all of it when nothing is echoed: that is a captured output)."""
    def pump():
        for chunk in iter(lambda: stream.read(512), ""):
            if echo:
                echo.write(chunk)
                echo.flush()
                keep.append(chunk)
                while sum(map(len, keep)) > 4096 and len(keep) > 1:
                    keep.pop(0)
            else:
                keep.append(chunk)
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    return t


def _popen(cmd, root: Path, env: dict) -> subprocess.Popen:
    # Own process group: the terminal's Ctrl-C reaches the client, which decides what it means.
    wait_if_stopping()
    return _track(subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True), root)


# Every run's agent this process leads, by pid (its process group's id), with its instance's folder: what a service
# that starts runs ends before it goes (stop_runs_on_signal).
_LIVE: dict[int, tuple[subprocess.Popen, Path]] = {}
_LIVE_LOCK = threading.RLock()


def _track(proc: subprocess.Popen, root: Path) -> subprocess.Popen:
    with _LIVE_LOCK:
        _LIVE[proc.pid] = (proc, Path(root))
    from . import broker as brokers
    if brokers.closing:                              # end_all_runs may have looked just before: it starts nothing
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        wait_if_stopping()
    return proc


def _end_run(proc: subprocess.Popen, root: Path) -> None:
    """Nothing a run started outlives it, before anything of it is settled (B9): its whole process group, then any
    process left in the instance's folder that slipped out of the group (kill.end_left_in)."""
    from . import kill
    try:
        gate.stop_group(proc)
        kill.end_left_in(root)
    finally:
        with _LIVE_LOCK:
            _LIVE.pop(proc.pid, None)


_telling: list[str] = []         # instances whose reply's thread is taking what it stopped, until their journal says so


def end_all_runs() -> None:
    """Every run's agent, and this process's other children: the commands they had asked their brokers for, on this Mac or
    on a host, and the stages of a gate (a settle's, a coding handoff's). They went on after a restart of the API, with
    nobody to stop them. All at once, as launchd kills a service 5 seconds after its
    SIGTERM. Then what slipped out of their groups (_end_run)."""
    from . import broker as brokers
    with _LIVE_LOCK:
        live = list(_LIVE.values())
    stopped = brokers.close_all()
    left = gate.stop_groups([p for p, _ in live]
                            + [p for _, going in stopped for p in going if isinstance(p, subprocess.Popen)]
                            + list(gate._STAGES), kill_s=1)
    if left:
        log(f"{len(left)} process(es) killed with the service, but not gone yet")

    def tell(b, going):                              # beside the rest: a journal's lock may be held for a while
        try:
            _tell_stopped(b.root, list(going.values()), "when the service I was answering through was restarted")
        except Exception as e:
            log(f"{b.name}: not told what was stopped with the service ({type(e).__name__}: {e})")
    telling = [threading.Thread(target=tell, args=one, daemon=True) for one in stopped]
    for t in telling:
        t.start()
    until = time.monotonic() + 1
    for t in telling:
        t.join(max(0.0, until - time.monotonic()))
    while _telling and time.monotonic() < until:     # a reply that was just ending says its own
        time.sleep(0.02)
    for proc, root in live:
        _end_run(proc, root)


def wait_if_stopping() -> None:
    """In a process that is being stopped, a reply's thread goes no further: it starts no agent, and settles nothing while
    what it had running may still write. What it changed is settled at the instance's next run (_reconcile)."""
    from . import broker as brokers
    while brokers.closing and threading.current_thread() is not threading.main_thread():
        time.sleep(0.05)


def _finish(proc: subprocess.Popen, root: Path) -> None:
    """A driven agent's end: up to 15 s to finish on its own (its journal entry, its last reply), then its whole
    process group is ended — and on a normal end too, whatever it left running (_end_run, B9)."""
    if proc.poll() is None:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
    _end_run(proc, root)


def _start(cmd, root: Path, env: dict, capture: bool, interactive: bool) -> subprocess.Popen:
    """An undriven run's agent, leading a process group of its own, so that it and everything it starts end together
    (gate.stop_group). An autonomous run gets its own session too; a terminal conversation stays in the terminal's
    session and is handed the terminal (_give_terminal), so Ctrl-C and what is typed still reach it."""
    group = {"process_group": 0} if interactive else {"start_new_session": True}
    return _track(subprocess.Popen(cmd, cwd=root, env=env, stderr=subprocess.PIPE, text=True,
                                   stdout=subprocess.PIPE if capture else None, **group), root)


def _give_terminal(proc: subprocess.Popen):
    """Make the agent's group the terminal's foreground group, as the supervisor's own group was while they shared it;
    returns how to take it back, or None (no terminal in the foreground, or not the main thread)."""
    if threading.current_thread() is not threading.main_thread():
        return None
    try:
        fd = sys.stdin.fileno()
        if not os.isatty(fd) or os.tcgetpgrp(fd) != os.getpgrp():
            return None
    except (OSError, ValueError):
        return None
    old = signal.signal(signal.SIGTTOU, signal.SIG_IGN)   # a background group's tcsetpgrp would stop it otherwise
    try:
        os.tcsetpgrp(fd, proc.pid)
        os.killpg(proc.pid, signal.SIGCONT)               # stopped on SIGTTIN, had it read before it had the terminal
    except OSError:
        signal.signal(signal.SIGTTOU, old)
        return None

    def take_back() -> None:
        try:
            os.tcsetpgrp(fd, os.getpgrp())
        except OSError:
            pass
        finally:
            signal.signal(signal.SIGTTOU, old)
    return take_back


class _Stopped(Exception):
    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def _trap_stop(saved: dict) -> None:
    """SIGTERM or SIGHUP to the supervisor during an undriven run (launchd stopping a service, a closed terminal)
    raises _Stopped in the main thread, so the run's process group is ended before the supervisor goes: the agent
    leads its own group now, and those signals used to reach it only because it shared the supervisor's. `saved`
    gets each handler replaced, before it is, to be put back. Nothing off the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return

    def on_stop(signum, frame):
        for s in STOP_SIGNALS:                            # one is enough: nothing interrupts the cleanup
            signal.signal(s, signal.SIG_IGN)
        raise _Stopped(signum)
    for s in STOP_SIGNALS:
        if signal.getsignal(s) is not signal.SIG_IGN:     # ignored stays so: `nohup shaft live` outlives its terminal
            saved[s] = signal.getsignal(s)
            signal.signal(s, on_stop)


def _trap_runs(saved: dict) -> None:
    """SIGTERM or SIGHUP to a process whose runs are driven from threads (the API service) or that keeps a
    conversation's agent between replies (the terminal client): every run's processes are ended first (end_all_runs),
    then the signal does what it was sent to do. Before, stopping the API service left its agents running with their
    locks gone (Codex on e77d5e5). What those runs changed is settled at their instance's next run (_reconcile).
    `saved` gets the handlers replaced, to be put back; nothing off the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return

    def on_signal(signum, frame):
        for s in STOP_SIGNALS:
            signal.signal(s, signal.SIG_IGN)
        from . import broker as brokers
        brokers.closing = True                            # before it looks at what there is: nothing starts after that
        log(f"stopping (signal {signum}): ending the processes of {len(_LIVE)} run(s) first")
        end_all_runs()
        for s in STOP_SIGNALS:
            signal.signal(s, saved.get(s, signal.SIG_DFL))
        os.kill(os.getpid(), signum)
        brokers.closing = False                           # still here: the handler it had before let it live
    for s in STOP_SIGNALS:
        if signal.getsignal(s) is not signal.SIG_IGN:
            saved[s] = signal.getsignal(s)
            signal.signal(s, on_signal)


def stop_runs_on_signal() -> None:
    """For the main thread of a service that starts runs in its own process (the API): see _trap_runs."""
    _trap_runs({})


def _record_cycle(name: str) -> None:
    """A live cycle starts: the scheduler's cycle clock (autonomy.record 'cycle': wake_gate's `since`, the commitment
    wakes' cutoff, the shown skip cleared). Stamped here, under the run lock and once its launch is ready, so every live
    cycle counts — a scheduled wake, `shaft live`, `shaft tick` — and a wake that found the instance busy or was refused
    counts none (Codex on the C15 lane: wake() stamped it before taking the lock, and a Busy wake moved the commitment
    cutoff past commitments no cycle saw). Trial replays never come here (trial.py). A failed stamp is logged, never
    the run's end."""
    from .autonomy import record
    try:
        record("cycle", name)
    except OSError as e:
        log(f"{name}: its cycle could not be recorded in schedule.json — {type(e).__name__}: {e}")


DRIVEN_LINGER_S = 15   # how long a driven run's output may stay open after the agent itself has exited
DRIVEN_POLL_S = 2      # how often the bound on a driven run looks


def _timed_out(name: str, root: Path, kind: str, budget: int, noted: bool = True) -> int:
    log(f"{name}: {kind} killed after {budget}s budget")
    print(f"{name}: {kind} exceeded its {budget}s budget and was stopped.", file=sys.stderr)
    if noted:
        journal_note(root, "Supervisor: run stopped", f"My {kind} run was stopped after its {budget // 60}-minute "
                     "budget, before I finished it. Whatever I had already written to my files was kept.")
    return 124


def _bound_driven(name: str, kind: str, proc: subprocess.Popen, root: Path, budget: int | None,
                  overran: threading.Event) -> tuple[threading.Event, threading.Thread]:
    """Bound a driven run (#102), whose driver reads the agent's output until it closes: past `budget` the run is
    ended and `overran` set; and once the agent has exited, output still held open after DRIVEN_LINGER_S (something
    it started kept the pipe) is ended too, so the driver returns and the run lock is let go. Set the returned event
    when the driver is back and join the thread; the watch then stops. It waits on that event, never time.sleep (see api's sweeper)."""
    done = threading.Event()

    def watch() -> None:
        ends = time.monotonic() + budget if budget else None
        exited = None
        while not done.wait(DRIVEN_POLL_S):
            now = time.monotonic()
            if proc.poll() is not None:
                exited = exited or now
                if now - exited > DRIVEN_LINGER_S:
                    log(f"{name}: {kind} exited but its output was still held open; ended what held it")
                    _end_run(proc, root)
                    return
            elif ends is not None and now > ends:
                overran.set()
                log(f"{name}: {kind} still running after its {budget}s budget; ending it")
                _end_run(proc, root)
                return

    thread = threading.Thread(target=watch, daemon=True, name=f"bound-{name}")
    thread.start()
    return done, thread


def _run(name: str, root: Path, kind: str, agent_args: list[str], interactive: bool,
         output: list[str] | None = None, driver=None, held: _Held | None = None, talk_id: str | None = None,
         model: dict | None = None) -> int:
    from . import doc_lead
    with doc_lead.writing(name) as writer:
        return _run_writing(name, root, kind, agent_args, interactive, output, driver, held, talk_id, model, writer)


def _run_writing(name: str, root: Path, kind: str, agent_args: list[str], interactive: bool, output: list[str] | None,
                 driver, held: _Held | None, talk_id: str | None, model: dict | None, writer) -> int:
    log(f"{name}: start {kind} {describe_knobs()}")
    if kind == "sleep":
        from . import metrics
        metrics.stats_before_sleep(name)
    shared = held is not None and held.shared
    with settling(name):     # never beside another reply's start, launch or settle (run_lock shared)
        along = held.along if held is not None else None
        others = shared and (_unsettled.get(name, 0) > 0 or alongside.active(name)) or along is not None and along.on
        if not others:
            _clean_tmp(root)
        run = {"before": _snapshot(root, _reconcile(name, root, **({"settle": False} if others else {}))),
               "seen": 0, "cseen": 0}
        if along is not None and along.on:
            run["before"].update(along.floor)
        if shared:
            _unsettled_reply(name, held, run["before"])
    if along is not None:
        along.started_from(run["before"])
    # A terminal talk is a whole conversation and has no budget. A driven reply (kind "api": one turn of a chat) does:
    # it holds the instance's run lock, and one that never ended held it from 13:12 to 22:27 (2026-11-24, #102), so
    # every wake of the instance, the due promises' among them, was skipped for nine hours.
    budget = (CYCLE_TIMEOUT_S if driver and kind == "api" else None) if interactive else (
        SLEEP_TIMEOUT_S if kind == "sleep" else CYCLE_TIMEOUT_S)
    via_broker = _asks_broker(root)
    with settling(name):     # one launch at a time: its staged files, and a broker run id (its start second) of its own
        _distinct_second(name)
        broker, cmd, env = _launch(name, root, kind, agent_args, budget, run["before"].get("code"), talk_id=talk_id,
                                   **({"shared": True} if shared else {}), **({"model": model} if model else {}))
    if shared:
        held.writes = lambda: list(broker.config_writes)     # what it set, should it end without its settle
    run["deadline"] = float(env["SHAFT_DEADLINE"]) if env.get("SHAFT_DEADLINE") else None
    # In a conversation Ctrl-C belongs to the agent (it ends the talk and writes its journal
    # entry). If the supervisor took it too, subprocess.run would kill the agent mid-entry.
    old_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN) if interactive and not driver else None
    old_stop: dict = {}
    stopped, refused = 0, None
    err_tail: list[str] = []
    out_all: list[str] = []
    deck_before = None
    try:
        if along is not None and along.on and not along.show(root):      # before anything counts it as a cycle
            raise RunRefused("it cannot be said that it works beside a conversation (.tmp/beside): not started")
        if kind == "live":
            from . import autonomy
            message_since = autonomy.message_cutoff(autonomy._state(), name)
            _record_cycle(name)
            from . import deck_history, doc_history, web_chat
            deck_before = web_chat._artifacts_now(name)
            deck_history.deliver_cycle(name, root)
            web_chat._docs_now(name)                # what is there before the cycle writes is a version of its own
            doc_history.deliver_cycle(name, root)
        if not driver:
            _trap_stop(old_stop)
        if driver:
            proc = _popen(cmd, root, env)
            overran = threading.Event()
            watcher, watching = _bound_driven(name, kind, proc, root, budget, overran)
            try:
                driver(proc)
            except Exception:
                if not overran.is_set():   # the driver failing because the bound ended the run is that end (124)
                    raise
            finally:
                watcher.set()
                watching.join(timeout=30)   # its own ending of the run is over before _finish ends it again
                _finish(proc, root)
            code = proc.returncode
            if overran.is_set():
                raise subprocess.TimeoutExpired(cmd, budget)
        else:
            proc = _start(cmd, root, env, output is not None, interactive)
            take_back, readers = None, []
            try:
                take_back = _give_terminal(proc) if interactive else None
                readers.append(_tee(proc.stderr, sys.stderr, err_tail))   # shown live; the tail explains a failure
                if output is not None:
                    readers.append(_tee(proc.stdout, None, out_all))
                pausable = held is not None and kind in PAUSABLE and not interactive
                ends = time.monotonic() + budget if budget else None
                while True:
                    try:
                        code = proc.wait(timeout=PAUSE_POLL_S if pausable else 2)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if ends is not None and time.monotonic() > ends:
                        raise subprocess.TimeoutExpired(cmd, budget)
                    if along is not None and along.on:
                        along.show(root)
                        if not along.come_back():     # a conversation still going on: it goes on beside it
                            along.hold_ledger()
                        continue
                    if pausable and replying(name):
                        if along is not None and along.enter(root):
                            along.hold_ledger()
                            continue
                        preparing = _unbegun(proc, via_broker, broker)
                        if preparing and not _refreshes(root, proc.pid):
                            raise _NotBegun
                        paused = _pause(name, root, kind, proc, held, run, broker, until=ends, preparing=preparing)
                        ends = ends + paused if ends is not None else None
                    elif along is not None and alongside.preparing(name):
                        along.enter(root, preparation=True)       # or not: it goes on, and the preparation gives up
            finally:
                if take_back:
                    take_back()
                _end_run(proc, root)   # nothing the run started outlives it, however it ended (B9): settled next
                for r in readers:
                    r.join(timeout=5)
                for pipe in (proc.stderr, proc.stdout):   # read to their end above: closed, never left to the GC
                    if pipe is not None and not any(r.is_alive() for r in readers):
                        pipe.close()
            if output is not None:
                output.append("".join(out_all))
    except subprocess.TimeoutExpired:
        code = _timed_out(name, root, kind, budget)
    except KeyboardInterrupt:
        code = 130
    except _Stopped as e:
        stopped, code = e.signum, 128 + e.signum
    except RunRefused as e:                     # on resuming after a pause: stopped where it was, nothing settled
        refused = e
    finally:
        if old_sigint is not None:
            signal.signal(signal.SIGINT, old_sigint)
        for s, handler in old_stop.items():
            signal.signal(s, handler)
        _note_fallback(model, broker)
        try:
            broker.stop()
        finally:
            if env.get("SHAFT_CODE_ROOT"):
                protected.remove(Path(env["SHAFT_CODE_ROOT"]))
    if refused:
        return _refused(name, refused)
    if kind == "live":
        failure = getattr(broker, "plan_wait_failure", None) if code else None
        if not isinstance(failure, tuple) or autonomy.wake_interval(name) is not None or not core.wake_on_messages(name):
            failure = None
        autonomy.finish_plan_wait(name, message_since, failure, getattr(broker, "peers_written", set()))
    if stopped:
        # The supervisor itself is being stopped: no gate now (launchd would kill it halfway). The run's group is
        # gone; what it changed is settled when the instance next runs (_reconcile). Then the signal does what it
        # was sent to do.
        log(f"{name}: {kind} stopped with the supervisor (signal {stopped}); its changes are settled at its next run")
        journal_note(root, "Supervisor: run stopped", f"My {kind} run was stopped with the supervisor (signal "
                     f"{stopped}) before I finished it. What I changed is checked when I next run.")
        os.kill(os.getpid(), stopped)
        return code
    if held is not None and held.stack is None and not (along is not None and along.on):
        # Ctrl-C while it had lent the instance to a reply (_pause): what it did was settled before that, and the
        # instance is the reply's now. A settle here tested, and could put back, what that reply was writing.
        log(f"{name}: {kind} interrupted while a reply had the instance; what it did was settled before the reply")
        return code
    log(f"{name}: end {kind} exit={code} broker_calls={broker.counts or {}}")
    unlink_beneath(root, ".tmp/yield")
    _clean_tmp(root)
    if code < 0 and not interactive:
        journal_note(root, "Supervisor: run stopped", f"My {kind} run was stopped from outside (signal {-code}) "
                     "before I finished it. Whatever I had already written to my files was kept.")
    elif code not in (0, 124, 130) and not interactive and not driver:
        why = "".join(err_tail).strip()[-1200:] or "(it printed nothing)"
        journal_note(root, f"Supervisor: {kind} failed", f"My {kind} run ended with an error (exit {code}), so it "
                     f"did not complete. What it printed last:\n\n```\n{why}\n```")
    _end_calls(name, root, broker)
    writer.end(code == 0)
    writes = list(broker.config_writes[run["cseen"]:])
    if along is not None:
        along.enter()                               # Talk was opened as it ended: he does not wait for its settle
    beside = along is not None and along.on and not _back_to_settle(name, root, along, run["before"], writes)
    with settling(name), core.timed_phases(f"{name}: settling its {kind}"):
        settle = partial(_settle, name, root, kind, run["before"], broker.handoffs[run["seen"]:])
        if along is not None:
            along.let_ledger_go()                   # its episode is written: its promises are judged with this commit
        settled = _settle_shared(name, held, settle, writes) if shared else settle(writes, defer_code=beside)
    measuring = None
    if beside:                                      # even when its commit failed: replies left their checks to it
        measuring = _hand_over(name, root, kind, along, held, run["before"])
        if measuring is None:                       # a reply left it something to check: all of it is, now
            with settling(name), core.timed_phases(f"{name}: settling its {kind} after the conversation"):
                settled = _settle(name, root, kind, run["before"], [], [])
    if deck_before is not None:
        web_chat._artifacts_made(name, deck_before)
    if kind == "live":
        from . import web_chat
        web_chat._docs_now(name)                    # what the cycle wrote is kept as versions
    if not settled:
        if measuring is not None:
            measuring.drop()
        return code or 1
    if kind in ("live", "sleep") and broker.root == (INSTANCES / name).resolve():
        _tell_broken(name, broker)
    if kind == "live":
        from . import metrics
        if held is not None and held.stack is not None:
            held.relabel(MEASURING)   # a waiting reply is told it waits for the measurement, not a cycle to pause
        with measuring or _YieldToReplies(name, kind, held) as yielding:
            metrics.after_cycle(name, yielding=yielding)
        if yielding.away:                           # its statistics go with the next commit
            return code
    with alongside.settling(name):
        look = _scrub_mind(name, root, run["before"])
        commit_state(name, "measurement", [], last_look=look)
    return code


def _to_gate(name: str, root: Path, before: dict, writes: list[dict]) -> str:
    """What a cycle beside a conversation, or a reply beside it, changed that only a settle with the instance to itself
    may check; '' when that is only its mind."""
    try:
        code = gate.changed(before["code"], gate.snapshot(root)) if before["code"] is not None else ["its code"]
        if code or not _code_clean(name, root):
            return ", ".join(code) or "its code"
        if writes or alongside.left_config(name):
            return "its config"
        if _core(root) != before["core"]:
            return "its core personality"
        return "" if safe_read(root, JOURNAL, "", errors="replace").startswith(before["journal"]) else "its journal"
    except Exception as e:                       # too big, unreadable: the whole settle says so
        return f"what could not be read ({type(e).__name__})"


def _back_to_settle(name: str, root: Path, along, before: dict, writes: list[dict]) -> bool:
    """A cycle beside a conversation has ended: True once it has the instance back for its settle, False when it may
    settle its mind at once, beside it."""
    said = False
    while not along.come_back():
        if alongside.talking(name):
            if not said and not (why := _to_gate(name, root, before, writes)):
                return False
            if not said:
                said = True
                log(f"{name}: its cycle has ended; {why} is checked when the conversation is over")
        time.sleep(0.5)
    return True


def _hand_over(name: str, root: Path, kind: str, along, held, before: dict):
    """A cycle has settled its mind beside a conversation. Its measurement (_YieldToReplies, lent to the replies from
    its start) once nothing is left to it to check, from when each reply checks its own changes; None if it got the
    instance back instead, to check what a reply left to it meanwhile."""
    while True:
        with alongside.deferring(name):
            if not _to_gate(name, root, before, []):
                measuring = _YieldToReplies(name, kind, held)
                measuring.lent()
                along.leave()
                return measuring
        if _back_to_settle(name, root, along, before, []):
            return None


def _tell_broken(name: str, broker: Broker) -> None:
    """A promise to the operator it settled as broken without telling him reaches him now (#239), as an urgent
    message from the instance (counted as a push, never held for the digest); the instance is told it was sent."""
    from . import commitments, messages

    def deliver(text: str) -> None:
        stamp = datetime.now()
        stem = f"{stamp:%Y%m%d-%H%M%S-%f}-from-{name}"
        broker._deliver("operator", f"{stem}.md",
                        f"From: {name}\nTo: operator\nKind: note\nDate: {stamp:%Y-%m-%d %H:%M}\n\n{text}\n",
                        "note", stamp, text, urgent=True)
        try:   # the instance's copy, for its morning brief: its failure never costs the operator's notice
            path = core.safe_write(INSTANCES / name, f"inbox/{stamp:%Y%m%d-%H%M%S-%f}-from-supervisor-promises.md",
                                   f"From: supervisor (promises)\nTo: {name}\nKind: note\nDate: {stamp:%Y-%m-%d %H:%M}"
                                   f"\n\nI told the operator: {text}\nList promises to him broken since your last "
                                   "morning brief in the next one.\n")
            messages.record(core.SUP_DIR, path, "supervisor (promises)", name, "note", stamp, text)
        except Exception as e:
            log(f"{name}: broken-promise note to the instance failed: {type(e).__name__}: {e}")
    try:
        sent = commitments.tell_broken(name, deliver)
    except Exception as e:   # never breaks the schedule; a notice recorded as sent is not sent again (never twice)
        log(f"{name}: broken-promise notice failed: {type(e).__name__}: {e}")
        return
    if sent:
        log(f"{name}: told the operator of broken promise(s) {', '.join(sent)}")


def _settle(name: str, root: Path, kind: str, before: dict, handoffs: list[dict],
            config_writes: list[dict] = (), rejected_to: Path | None = None, regating: dict | None = None,
            outcome: dict | None = None, defer_code: bool = False) -> bool:
    """_settle_now, one at a time for the instance in any process (a cycle beside a conversation, alongside.py). A
    settle that gates also takes the config lines the replies beside it left. A reply's, beside a cycle that is being
    settled right now, is left to the next commit: the operator's next turn never waits for one."""
    with alongside.settling(name, wait=not (defer_code and alongside.elsewhere(name))) as mine:
        if not mine:
            alongside.leave_unscrubbed(name, before.get("started") or datetime.now(), before.get("marks") or {})
            log(f"{name}: the cycle beside this reply is being settled; the reply's changes go with the next commit")
            return True
        if defer_code:
            return _settle_now(name, root, kind, before, handoffs, config_writes, rejected_to, regating, outcome, True)
        left = alongside.left_config(name)
        outcome = {} if outcome is None else outcome
        settled = _settle_now(name, root, kind, before, handoffs, left + list(config_writes), rejected_to, regating,
                              outcome)
        if left:
            alongside.config_settled(name)
        if not regating and outcome.get("result") in ("candidate-failed", "baseline-failed"):
            _tell_undone(name, root, kind, before.get("started"), left, outcome)
        elif not regating and outcome.get("result") == "held" and left:      # config lines are never held: undone now
            _tell_undone(name, root, kind, None, left, {**outcome, "files": [], "joined": []})
        if not regating and outcome.get("result") == "held" and outcome.get("held"):
            _note_replies_part(name, root, kind, before.get("started"), outcome)
        return settled


WRITES_TO = {"write_file": "path", "append_file": "path", "history": "save_as", "http_request": "save_to"}   # its argument
REPLIES_READ_MAX = 64 * 1024 ** 2       # a day's episodes past this are not read while the operator may be waiting


def _replies_wrote(root: Path, since: datetime | None) -> tuple[set[str], bool]:
    """The files my replies since `since` wrote with a file tool, and whether one may have written any other: it ran a
    command, or was stopped and left no log of its tools (their episodes)."""
    files, any_file, open_replies = set(), False, set()
    for rel in list_beneath(root, "memory/episodes"):
        if since is None or not rel.endswith(".jsonl") or rel[:10] < since.strftime("%Y-%m-%d"):
            continue
        if os.lstat(root / "memory/episodes" / rel).st_size > REPLIES_READ_MAX:
            any_file = True
            continue
        for line in safe_read(root, f"memory/episodes/{rel}", "", errors="replace").splitlines():
            if '"talk"' not in line:
                continue
            try:
                row = json.loads(line)
                at = datetime.fromisoformat(row["ts"]).astimezone()
                if row.get("kind") != "talk" or at < since.replace(microsecond=0).astimezone():
                    continue
                if row.get("role") == "user":
                    any_file = any_file or row.get("talk_id") in open_replies      # the turn before was stopped
                    open_replies.add(row.get("talk_id"))
                    continue
                open_replies.discard(row.get("talk_id"))
                for call in row.get("tools") or []:
                    result = str(call.get("result") or "")
                    if result.startswith(("(not run)", "(repeat: not run)")):
                        continue
                    if call["tool"] in ("run", "delegate_coding"):            # one that failed may have written too
                        any_file = True
                    elif (arg := WRITES_TO.get(call["tool"])) and not result.startswith("ERROR"):
                        args = str(call.get("args") or "")                    # may be cut in the log: no longer JSON
                        path = re.search(rf'"{arg}":\s*("(?:[^"\\]|\\.)*")', args)
                        if path is None and arg != "path" and len(args) < 200:
                            continue                                          # it only read
                        # as the gate names it: from the folder's top, whichever way it was written
                        rel_path = os.path.relpath(os.path.join(root.resolve(), json.loads(path[1])), root.resolve()) if path else ".."
                        if rel_path.startswith(".."):
                            any_file = True
                        else:
                            files.add(rel_path)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                continue
    return files, any_file or bool(open_replies)


def _replies_part(name: str, root: Path, kind: str, since: datetime | None, left: list[dict],
                  outcome: dict) -> tuple[list, list]:
    """Of what a settle held or undid, what replies had changed, and what they may have changed: those beside a cycle since
    `since`, and earlier ones whose change was held unchecked and is judged with this one (outcome "joined"). The run just
    settled is itself a reply: its change counts only if held, as it tells the operator of its own failure's cause.
    `left`: the config lines of the replies beside the cycle."""
    files, wrote, maybe = set(outcome.get("files") or []), set(), set()
    if kind == "live":
        try:
            wrote, any_file = _replies_wrote(root, since)
        except Exception as e:                       # what they wrote is the instance's file: never the settle's end
            log(f"{name}: what its replies wrote could not be read ({type(e).__name__}: {e})")
            any_file = True
        maybe = set(files) if any_file else maybe
    elif kind.startswith(("talk", "api")) and outcome.get("result") == "held":
        wrote = set(files)
    for mine, unsure in outcome.get("joined") or []:
        wrote, maybe = wrote | set(mine), maybe | set(unsure)
    return (sorted(wrote & files) + sorted({w["key"] for w in left} & set(outcome.get("lines") or [])),
            sorted(maybe & files - wrote))


def _note_replies_part(name: str, root: Path, kind: str, since: datetime | None, outcome: dict) -> None:
    """With a change just held: what of it was made in replies, to tell the operator if its next gate undoes it."""
    from . import gate_held
    mine, unsure = _replies_part(name, root, kind, since, [], outcome)
    if mine or unsure:
        try:
            gate_held.note(name, outcome["held"], replies=[mine, unsure])
        except (OSError, ValueError) as e:
            log(f"{name}: what replies changed is not noted with its held change ({type(e).__name__}: {e})")


ASK_AGAIN = ("If I told the operator it was done, it no longer is. I look at what was asked in that conversation, do it again "
             "without what failed, and tell the operator how it went.")


def _tell_undone(name: str, root: Path, kind: str, since: datetime | None, left: list[dict], outcome: dict) -> None:
    """A cycle's changes and those of the replies beside it failed the tests together and all are off. A reply may have
    told the operator that its change was done: both are told that it is not. `left`: the replies' config lines."""
    mine, unsure = _replies_part(name, root, kind, since, left, outcome)
    if not mine and not unsure:
        return
    if outcome.get("secret"):                        # it held a secret, which may be in a file's name
        mine, unsure = (["part of my code"], []) if mine else ([], ["part of my code"])
    _tell(name, root, "what I changed while answering the operator was put back",
          ("The tests failed on what my cycle and my replies to the operator changed together, so all of it was put back. "
           if outcome.get("result") == "candidate-failed" else
           "The tests were failing for a reason of their own, and what I changed could not be kept until they pass. ")
          + (f"My replies had changed {', '.join(mine)}. " if mine else "")
          + (f"A command I ran in a reply, or a reply that was stopped, may also have changed {', '.join(unsure)}. "
             if unsure else "")
          + ASK_AGAIN
          + (f" A copy of what was put back is in {outcome['mine']}." if outcome.get("mine") else ""))
    _push_undone(name, root, mine, unsure, outcome.get("secret"))


def _push_undone(name: str, root: Path, mine: list[str], unsure: list[str], secret=False,
                 because: str = "The tests failed, so") -> None:
    """Tell the operator that what replies changed (`mine`), or may have changed (`unsure`), is off the code."""
    from . import redact, webpush
    which = " and ".join(filter(None, (", ".join(mine), "perhaps " + ", ".join(unsure) if unsure else "")))
    try:                                             # a file's name can hold a secret itself
        secret = secret or redact.scrub(which, redact.secret_values(root))[1] > 0
    except Exception as e:
        secret = True
        log(f"{name}: the secrets to keep out of a notification could not be read ({type(e).__name__}: {e})")
    which = "" if secret else f" ({which})"
    log(f"{name}: undone, though a reply may have said it was done{which}")
    try:
        webpush.notify({"title": f"{name}: a change was put back", "url": "/overview", "tag": f"undone-{name}",
                        "body": f"{because} what it {'' if mine else 'may have '}changed while answering you was "
                                f"put back. It was asked to do it again.{which}"[:300]})
    except Exception as e:
        log(f"{name}: push to the operator failed ({type(e).__name__}: {e})")


def _held_undone(name: str, root: Path, subject: str, text: str, meta: dict, outcome: dict | None = None,
                 **push) -> None:
    """Tell the instance that a change it held is off its code for good, and the operator too when replies had made it."""
    mine, unsure = meta.get("replies") or ([], [])
    _tell(name, root, subject, text + (f"\n\nI made it, or part of it, while answering the operator. {ASK_AGAIN}"
                                       if mine or unsure else ""))
    if mine or unsure:
        _push_undone(name, root, mine, unsure, (outcome or {}).get("secret"), **push)


def _settle_now(name: str, root: Path, kind: str, before: dict, handoffs: list[dict],
                config_writes: list[dict] = (), rejected_to: Path | None = None, regating: dict | None = None,
                outcome: dict | None = None, defer_code: bool = False) -> bool:
    """Everything enforced after the instance acted: append-only journal, core-personality pace, the
    test gate on code and on the config.env lines it set (revert on failure), the commit, probation and
    the personality check. Returns False if the commit failed.
    A refused sandbox leaves changes unsettled. A failed gate is reverted whatever its cause; when the cause was
    the supervisor's side (the baseline: _cause), the
    change is also held (gate_held) and re-gated once the baseline is green (regate_held). `regating`: the held change
    this settle gates again — a red baseline then counts one more try instead of holding it twice. `outcome`, when
    given: filled with how the gate ended ({"result": kept / candidate-failed / held / dropped / baseline-failed,
    "why", "failing", "mine"}); left empty when there was nothing to gate. Every gate is a row of record(kind="gate").
    `defer_code`: another reply of the instance is still running beside this one (run_lock shared): the code, the
    journal, the core personality and config.env, which it may be changing now, are left as they are, unrecorded and
    uncommitted outside the mind, for the last reply's settle to check whole — gating or putting back a file under a
    running reply would undo its work as it does it."""
    with core.timed_phase("journal and core"):
        notes = ((None, None) if defer_code else
                 (enforce_journal(root, before["journal"]), enforce_core(name, root, before["core"])))
    for note in notes:
        if note:
            log(f"{name}: {note}")
            journal_note(root, "Supervisor", note)

    try:
        with core.timed_phase("code snapshot"):
            after = gate.snapshot(root) if before["code"] is not None else None
        too_big = None if after is not None else "it was already too big when the run began"
    except TreeTooBig as e:
        after, too_big = None, str(e)
    touched = gate.changed(before["code"], after) if after is not None else []
    unchecked: list[dict] = []
    if (touched or config_writes) and after is not None and not defer_code and regating is None:
        base, unchecked = _with_unchecked(name, before["code"])
        if outcome is not None:
            outcome["joined"] = [m["replies"] for m in unchecked if m.get("replies")]
        before = {**before, "code": base}
        touched = gate.changed(base, after)
    linked = gate.refused(after) if after is not None else []
    touched = sorted(set(touched) | set(linked))      # a link in a code path is a change whatever it was before
    configured = sorted({w["key"] for w in config_writes}) if after is not None else []
    kept: list[str] = []
    approved = after          # what the gate judged: the next run's approved code; None: no record (a failed gate)
    if defer_code:
        approved = None       # unrecorded: the last reply's settle compares the code from its own start
        if touched or configured or too_big:
            log(f"{name}: {kind}'s code changes ({', '.join(touched + configured) or too_big}) left to the reply still "
                "running beside it, which checks them when it ends")
    elif too_big:
        approved = None
        if rejected_to:       # code not a run's own, which cannot be copied aside: left as it is, not put back
            raise RunRefused(f"its code is too big to check ({too_big}); nothing was put back")
        _too_big_to_check(name, root, before["code"], config_writes, too_big)
    elif touched or configured:
        kept_reason = ""
        # Plugins and tests run in processes of their own, so the next reply may start with them unchecked; shaft/ is
        # the agent that answers it, and config lines are never held: those checks end first.
        apart = not configured and not linked and all(p.startswith(("plugins/", "tests/")) for p in touched)
        if linked:   # fail closed, untested: code paths hold no links, hard links or pipes (gate.Link, gate.Invalid)
            ok, test_log = False, ("== links ==\nA link, a hard link or a pipe where code belongs is never kept, "
                                   "whatever it points to: " + ", ".join(
                                       f"{p} -> {after[p].target}" if isinstance(after[p], gate.Link)
                                       else f"{p}: {after[p].why}" for p in linked))
        else:
            try:
                config = safe_read_bytes(root, "config.env", b"")
                copies = SUP_DIR / "protected" / name
                with protected.copy(after, copies, name, config, instance=root) as tree:
                    with core.timed_phase("gate"), gate.giving_way(partial(waiting_replies, name), apart):
                        ok, test_log = gate.run_tests(tree, HOME, env_root=root, data_root=root)
            except Exception as e:   # a failed copy is a failed gate, never an unchecked change kept
                # The copy is the supervisor's machinery (a protected-copy regression reverted tundra's changes):
                # the baseline's, unless the change itself made it impossible (too big, an entry never copied).
                ok, test_log = False, gate.Output(
                    f"== protected copy ==\n{type(e).__name__}: {e}",
                    "candidate" if isinstance(e, (TreeTooBig, ValueError)) else "baseline",
                    f"the gate's protected copy of my code failed ({type(e).__name__}: {e})")
        if getattr(test_log, "refused", False):
            raise RunRefused(test_log.why)   # keep code/config unsettled; no revert, hold attempt or probation
        verdict = None
        try:   # the comparisons with the code before the change run tests too: they give way as the gate does
            with gate.giving_way(partial(waiting_replies, name), apart):
                if not ok and getattr(test_log, "own_only", False) and test_log.own_signatures:
                    try:
                        if config_writes:
                            config = gate.config_without(config.decode(), config_writes)[0].encode()
                        with protected.copy(before["code"], copies, name, config, instance=root) as base:
                            old = gate.own_tests_failures(base, HOME, env_root=root, data_root=root)
                        if old and all(n in old and old[n].replace(str(base), str(tree)) == sig
                                       for n, sig in test_log.own_signatures.items()):
                            kept_reason = ("kept: its only failures fail the same way before the change: "
                                           + ", ".join(sorted(test_log.own_signatures)))
                            ok = True
                    except gate.GaveWay:
                        raise
                    except Exception as e:  # no comparison: retain the original failed verdict
                        log(f"{name}: could not compare own tests with approved code: {type(e).__name__}: {e}")
                if apart and not ok and not getattr(test_log, "waits", False):
                    verdict = _cause(name, root, before["code"], test_log)
        except gate.GaveWay as g:
            ok, test_log = False, gate.stopped(g)
        files = touched + (["config.env"] if configured else [])
        if regating and not configured and getattr(test_log, "waits", False) and getattr(test_log, "for_reply", False):
            test_log.gave_way = True             # its shared part stopped for the reply too: no try spent
        gave_way = getattr(test_log, "gave_way", False)
        held_on, held_result = ("", "") if ok or configured or linked or not getattr(test_log, "waits", False) \
            else _hold_on_code(name, root, before["code"], after, touched, test_log, regating)
        if ok:
            kept = files
            # #243: changes held on the code that this gate's tree carried passed it too (shared part included):
            # committed with it, never left out of a commit whose code may depend on them (Codex review).
            riders = _riders(name, after, regating)
            kept = sorted(set(kept) | {p for m in riders for p in m["files"]})
            if kept_reason:
                log(f"{name}: code change {kept_reason}")
                with contextlib.suppress(OSError):   # a note that cannot be written never stops the commit
                    journal_note(root, "Supervisor: code change kept", kept_reason)
            else:
                log(f"{name}: code change passed tests: {touched} config: {configured}")
            from . import gate_held
            gate_held.log_run(name, "re-gated" if regating else "kept", files, result="kept" if regating else "")
            if outcome is not None:
                outcome.update(result="kept", why="", failing=[], mine="")
        elif held_result:
            # #243: only the shared tests' clock failed and every check of the change passed: it stays on the code,
            # neither approved nor committed, and a run starts from it (_reconcile) until its re-gate settles it.
            approved = None
            from . import gate_held
            why = test_log.why
            log(f"{name}: code change held on its code ({held_result}{f' as {held_on}' if held_on else ''}): {touched}"
                f" — {why}{'' if gave_way else '; every check of the change passed'}")
            if not (gave_way and regating):
                gate_held.log_run(name, "re-gated" if regating else "held", files, why, [], test_log, held_on,
                                  held_result if regating else "", gave_way=gave_way)
            _drop_unchecked(name, unchecked)
            if outcome is not None:
                outcome.update(result=held_result, why=why, failing=[], mine="", gave_way=gave_way, held=held_on, on_code=True,
                               files=list(touched))
            if gave_way and not regating:         # no message: it would wake me before the checks can run again
                journal_note(root, "Supervisor: code change not checked yet",
                             f"The operator's next message came while my change to {', '.join(touched)} was being "
                             "tested, so the tests stopped for it. The change is on my code and I can use it, but it is "
                             "neither checked nor committed yet. It is tested again as soon as I am idle, and put back "
                             "if a test fails (I will be told the outcome in my inbox).")
            elif not regating:
                text = (f"held on my code: {why}. My change to {', '.join(touched)} passed every check that reads it; "
                        "it was not taken off my code and I can use it now, but it is not committed yet. It is gated "
                        "again automatically once the shared tests pass (I will be told the outcome here).")
                journal_note(root, "Supervisor: code change held on my code", text)
                _tell(name, root, "code change held on my code (the shared tests have not passed yet)", text)
        elif gave_way and regating:   # it was held off the code: back there, no verdict and no try spent
            approved = None
            _put_back(name, root, before["code"], touched)
            log(f"{name}: re-gate of {regating['id']} stopped for a reply to the operator; it stays held")
            if outcome is not None:
                outcome.update(result="held", why=test_log.why, failing=[], mine="", gave_way=True)
        else:
            approved = None   # a failed gate records nothing: the record before it is what was put back
            if getattr(test_log, "secret_leak", False):   # #104: no copy of a secret into notes/ or the mind store
                saved, mine, not_mine = "", "", "it held one of my secrets"
            else:
                saved = _keep_rejected(name, rejected_to, after, touched) if rejected_to else ""
                mine, not_mine = _keep_for_instance(root, after, touched)
            _put_back(name, root, before["code"], touched)
            back = gate.revert_config(root, list(config_writes))
            undone = touched + ([f"config.env ({', '.join(back)})"] if back else [])
            names = gate.failing_tests(test_log)
            kept_at = next((l[len("full log: "):] for l in test_log.splitlines() if l.startswith("full log: ")), "")
            cause, why = verdict or _cause(name, root, before["code"], test_log)
            failing = list(getattr(test_log, "failing", ())) or names
            held, result = "", "candidate-failed"
            if cause == "baseline":
                held, result = _hold(name, root, before["code"], after, touched, why, failing, regating)
            _drop_unchecked(name, unchecked)
            log(f"{name}: code change FAILED tests, reverted: {touched} config: {back}"
                + (f"; failing: {'; '.join(names)}" if names else "") + (f"; full log {kept_at}" if kept_at else "")
                + (f"; the rejected files are kept in {saved}" if saved else "")
                + (f"; a copy for the instance in {mine}" if mine else "")
                + (f"; no copy for the instance: {not_mine}" if not_mine else "")
                + (f"; not the change's failure: the gate's baseline is red ({why})"
                   + (f", the change held as {held}" if held else f", {result}") if cause == "baseline" else ""))
            from . import gate_held
            gate_held.log_run(name, "re-gated" if regating else result, files, why, failing, test_log, held,
                              result if regating else "")
            if outcome is not None:
                outcome.update(result=result, why=why, failing=failing, mine=mine, files=list(touched), lines=list(back),
                               held=held, secret=getattr(test_log, "secret_leak", False))
            if held and not regating:
                text = (f"held: the gate's baseline is red — {why}. My change to {', '.join(touched)} did not fail "
                        "it; it was taken off my code and held, not lost, and it will be re-gated automatically "
                        "when the baseline is green (I will be told the outcome here)."
                        + (f" The config lines I set ({', '.join(back)}) were undone and are not held: set them "
                           "again then." if back else "")
                        + (f" A copy of what I wrote is in {mine} (a copy, not code)." if mine else "")
                        + ("\n\nFailing:\n" + "\n".join(f"- {n}" for n in failing) if failing else ""))
                journal_note(root, "Supervisor: code change held", text)
                _tell(name, root, f"code change held (the gate's baseline is red)", text)
            elif undone and not regating:
                journal_note(root, "Supervisor: code change reverted",
                             "My changes to " + ", ".join(undone) + " were reverted because the tests failed."
                             + (f" The failure was not theirs — the gate's baseline is red ({why}) — but they "
                                "could not be held." if cause == "baseline" else "")
                             + (f" The rejected files are kept in {saved}." if saved else "")
                             + (f" What I wrote is kept in {mine}, as it was when the tests ran (a copy, not code:"
                                " nothing runs it)." if mine else "")
                             + (f" A copy of what I wrote could not be kept ({not_mine})." if not_mine else "")
                             + ("\n\nFailing tests:\n" + "\n".join(f"- {n}" for n in names) if names else "")
                             + "\n\nLast lines of the test output:\n\n```\n" + test_log[-1500:] + "\n```")
    if not defer_code:   # deferred: its config lines are the last settle's to gate, never the operator's
        _commit_outside_config(name, root, list(config_writes) if "config.env" in kept else [])
        _commit_outside_drive(name, root)
    applied = [h for h in handoffs if h.get("applied")]
    note = "\n".join(f"Delegated to {h['model']} at the instance's request (${h['usd']:.2f}): {h['summary'][:300]} "
                     f"[{', '.join(h['files'])}]" for h in applied)
    if kept:
        delegated = sorted({f for h in applied for f in h["files"]} & set(kept))
        record = {"ts": datetime.now().isoformat(timespec="seconds"), "files": kept, "delegated_files": delegated,
                  "handoffs": len(applied)}
        (SUP_DIR / "code_changes").mkdir(parents=True, exist_ok=True)
        with (SUP_DIR / "code_changes" / f"{name}.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
    with core.timed_phase("secret scrub"):
        look = _scrub_mind(name, root, before)
    with core.timed_phase("commit"):
        committed = commit_state(name, kind, kept, note=note, gated=after, last_look=look)
    _check_kept(name, root, after, kept)
    if approved is not None:
        # #243: a change held on the code is never approved by a settle that did not gate and commit it (a run that
        # changed nothing, or a failed commit): its files stay at their base in the record (Codex review).
        approved = _without_held(name, approved, regating, committed and bool(kept))
        _record_approved(name, root, approved)
    if not committed:
        return False
    if kept:
        _retire_riders(name, root, after, regating)
    _drop_unchecked(name, unchecked)             # replaced or undone by this change: their base is no longer true
    from . import metrics   # judged outcomes, calibration stats, probation of self-changes
    if kept:
        head = git_wt(root, "rev-parse", "HEAD").stdout.strip()
        from . import trial
        with core.timed_phase("probation"):
            tried = trial.match(name, root, kept, before["code"])
            metrics.start_probation(name, head, kept, trial=tried)
        if tried:
            log(f"{name}: kept change is trial {tried['id']}'s ({tried['verdict']})")
            if tried["verdict"] == "worse":
                journal_note(root, "Supervisor: change adopted against its trial",
                             f"I adopted the change I trialled in {tried['id']} although the trial found it worse "
                             f"(lost {tried['L']}, won {tried['W']}, tied {tried['T']} replayed cycles). It is on "
                             f"probation and will be reverted on any drop in my judged success.")
    pers = _personality(root)
    # Beside a cycle (alongside.py) it is the cycle's settle that judges it: a spoken turn never waits for a judge.
    if pers and pers != before["personality"] and not alongside.elsewhere(name) and judge_ok():
        try:
            with core.timed_phase("personality check"):
                metrics.check_personality(name)
                metrics.write_stats(name)
        except Exception as e:   # measurement never breaks a run
            log(f"{name}: personality check failed: {type(e).__name__}: {e}")
    return True


def _cause(name: str, root: Path, approved: dict | None, test_log: str) -> tuple[str, str]:
    """Whose failure a failed gate was, and why (gate.Output): "baseline" — the supervisor's side — or "candidate".
    When the only check of the change that failed is the supervisor's instance part, its failing tests are run once
    more against the approved code (a protected copy, like the gate's): failing there too, they fail whatever the
    change, so the failure is the baseline's — a test that fails only with the change is the change's. A gate that says
    nothing of its cause (a plain text: the links check, a stand-in) is the change's, as every failure was before M2."""
    cause = getattr(test_log, "cause", None) or "candidate"
    why = getattr(test_log, "why", "") or "a check of the change failed"
    recheck = list(getattr(test_log, "recheck", ()))
    if cause != "candidate" or not recheck or not approved:
        return cause, why
    try:
        with protected.copy(approved, SUP_DIR / "protected" / name, name, safe_read_bytes(root, "config.env", b""),
                            instance=root) as tree:
            base = gate.instance_part_failures(tree)
    except gate.GaveWay:
        raise
    except Exception as e:   # no answer: the gate's verdict stands as the change's
        log(f"{name}: the failing supervisor tests could not be run on its approved code: {type(e).__name__}: {e}")
        return cause, why
    if base is not None and set(recheck) <= set(base):
        return "baseline", ("the supervisor's tests that read my code fail on my approved code too, so not because of "
                            f"the change: {'; '.join(recheck[:5])}" + (" …" if len(recheck) > 5 else ""))
    return cause, why


def _hold(name: str, root: Path, before: dict, after: dict, touched: list[str], why: str, failing: list[str],
          regating: dict | None) -> tuple[str, str]:
    """Hold a change the baseline failed (gate_held): (its id or "", the result). A held change gated again counts one
    more try, dropped after gate_held.TRIES. Nothing to hold (only config lines) or a hold that could not be written
    is "baseline-failed": reverted, as before M2, and said so."""
    from . import gate_held
    if regating is not None:   # an on_code change was just put back: from now on it is held off the code
        if gate_held.retried(name, {**regating, "on_code": False}, why, failing):
            return regating["id"], "held"
        return "", "dropped"
    code = [p for p in touched if isinstance(after.get(p), bytes) or p not in after]
    if not code or code != touched:
        return "", "baseline-failed"
    try:
        head = git_wt(root, "rev-parse", "HEAD", check=False).stdout.strip()
    except Exception as e:   # the base digests are what re-applying checks; the commit is for reading
        head = f"unknown ({type(e).__name__}: {e})"
    try:
        hid = gate_held.save(name, head, before, after, touched, why, failing)
    except (OSError, ValueError) as e:
        log(f"{name}: a code change the gate's baseline failed could NOT be held: {type(e).__name__}: {e}")
        return "", "baseline-failed"
    log(f"{name}: code change held as {hid} until the gate's baseline is green: {touched}")
    return hid, "held"


def _with_unchecked(name: str, code: dict) -> tuple[dict, list[dict]]:
    """`code`, what a run started from, without the changes whose gate stopped for a reply before its verdict
    (gate.giving_way), and those changes: the run's change is judged together with them, as if made in one run. Left
    in the baseline, a test they broke would be blamed on the later change, or taken as failing before it."""
    from . import gate_held
    unchecked = []
    for meta in reversed(gate_held.pending(name)):
        if meta.get("gave_way") and gate_held.on_code(meta, code):
            code = gate_held.base_code(name, meta, code)
            unchecked.append(meta)
    return code, unchecked


def _drop_unchecked(name: str, unchecked: list[dict]) -> None:
    """Their files went into the later change, held or put back whole with it: no longer held on their own."""
    from . import gate_held
    for meta in unchecked:
        if meta["id"] not in {m["id"] for m in gate_held.pending(name)}:
            continue
        gate_held.drop(name, meta["id"])
        gate_held.log_run(name, "re-gated", sorted(meta["files"]), "joined to a later change of mine",
                          held=meta["id"], result="dropped")
        log(f"{name}: held code change {meta['id']} joined to a later change")


def _riders(name: str, code: dict | None, regating: dict | None) -> list[dict]:
    """The instance's changes held on the code that `code` still carries, but the one being re-gated (#243)."""
    from . import gate_held
    if code is None:
        return []
    return [m for m in gate_held.pending(name)
            if gate_held.on_code(m, code) and (regating is None or m["id"] != regating["id"])]


def _without_held(name: str, approved: dict, regating: dict | None, committed: bool) -> dict:
    """`approved` with each change held on the code that this settle did not commit back at its base (#243): one it
    carried without gating it (nothing touched), or any when the commit failed. The re-gated change itself is approved
    only when its own commit succeeded. Holds stacked on one file (A held as B, then B as C; one per reply since the
    settle before a reply defers the shared tests) are undone newest first until none stands: undoing only the one on
    the code approved the ungated B (Codex review, 2026-12-15)."""
    from . import gate_held
    if committed:
        return approved   # committed: its riders and the re-gated change went in with it
    undone: set[str] = set()
    while (meta := next((m for m in reversed(gate_held.pending(name))
                         if m["id"] not in undone and gate_held.on_code(m, approved)), None)):
        undone.add(meta["id"])
        approved = gate_held.base_code(name, meta, approved)
    return approved


def _retire_riders(name: str, root: Path, after: dict, regating: dict | None) -> None:
    """Changes held on the code that a passing, committed gate carried are kept: no longer held (#243)."""
    from . import gate_held
    for meta in _riders(name, after, regating):
        files = sorted(meta["files"])
        gate_held.drop(name, meta["id"])
        gate_held.log_run(name, "re-gated", files, "kept with a later change that passed the gate",
                          held=meta["id"], result="kept")
        log(f"{name}: held code change {meta['id']} (on its code) kept and committed with a later change")
        _tell(name, root, "held code change kept",
              f"re-gated: kept — my change to {', '.join(files)}, held on my code, passed the gate with a later change "
              "of mine and is committed.")


def _hold_on_code(name: str, root: Path, before: dict, after: dict, touched: list[str], test_log,
                  regating: dict | None) -> tuple[str, str]:
    """Hold a change on the instance's code (#243, gate_held on_code): (its id, "held"), ("", "dropped") when a re-gate
    of one found the clock out again for the last of its tries (it stays on the code, unapproved: the next run's
    _reconcile gates it), or ("", "") when it cannot be held so — a change of code it does not only write or delete,
    a re-gate of a change held off the code, a hold that could not be written — and the gate's usual way applies."""
    from . import gate_held
    if regating is not None:
        if not regating.get("on_code"):
            return "", ""
        if getattr(test_log, "gave_way", False):   # no try of it: nothing was found
            return regating["id"], "held"
        return (regating["id"], "held") if gate_held.retried(name, regating, test_log.why, []) else ("", "dropped")
    if any(not isinstance(after.get(p), bytes) and p in after for p in touched):
        return "", ""
    try:
        head = git_wt(root, "rev-parse", "HEAD", check=False).stdout.strip()
    except Exception as e:
        head = f"unknown ({type(e).__name__}: {e})"
    try:
        return gate_held.save(name, head, before, after, touched, test_log.why, [], on_code=True,
                              gave_way=getattr(test_log, "gave_way", False)), "held"
    except (OSError, ValueError) as e:
        log(f"{name}: a code change only the shared tests' clock failed could NOT be held on its code: "
            f"{type(e).__name__}: {e}")
        return "", ""


def _tell(name: str, root: Path, subject: str, text: str) -> None:
    """A message from the gate in the instance's inbox (read at its next wake) and the message log. Best effort: a
    message that cannot be written is logged, never a reason to leave a settle halfway."""
    from . import messages
    stamp = datetime.now()
    try:
        path = safe_write(root, f"inbox/{stamp:%Y%m%d-%H%M%S-%f}-from-supervisor-gate.md",
                          f"From: supervisor (the test gate)\nTo: {name}\nKind: gate\nDate: {stamp:%Y-%m-%d %H:%M}\n"
                          f"Subject: {subject}\n\n{text.strip()}\n")
        messages.record(SUP_DIR, path, "supervisor", name, "gate", stamp, text)
    except (OSError, UnsafePath) as e:
        log(f"{name}: gate message NOT delivered ({subject}): {e}")


def regate_held(name: str) -> None:
    """Re-gate an instance's held changes, if it is idle and unpaused."""
    _regate_held(name)


def _regate_held(name: str) -> bool:
    """Gate the instance's held changes again (gate_held), oldest first, once a warm-up found the gate's baseline green
    (`shaft gate regate`, started by the scheduler after it). Each is put back on the code as it is now — only if every
    file it touched is still as it was when held; otherwise it is dropped — and settled like any run's change: kept and
    committed if the gate passes, reverted if a test of it fails, held for another try if the baseline is red again.
    The instance is told each outcome in its inbox. Under its run lock, never waiting for it: a busy or paused instance
    waits until it is idle and unpaused. False when no attempt was made."""
    from . import gate_held
    from .core import paused
    if not gate_held.pending(name):
        return False
    if paused(name):
        log(f"{name}: held code changes not re-gated now: the instance is paused")
        return False
    root = instance_root(name)
    try:
        with run_lock(name, wait=False, kind="re-gate"):
            _reconcile(name, root)   # what an interrupted run left may itself be held, unchecked: before they are listed
            # The unchecked one first: a failure of it would be blamed on another gated with it on the code.
            for meta in sorted(gate_held.pending(name), key=lambda m: not m.get("gave_way")):
                approved = _reconcile(name, root)
                if meta["id"] not in {m["id"] for m in gate_held.pending(name)}:
                    continue   # kept as a rider of a passing gate (an earlier one's, _reconcile's): its record is gone
                files = sorted(meta["files"])
                when = meta.get("held_at", "?").replace("T", " ")
                if meta.get("on_code") and not gate_held.on_code(meta, approved):
                    gate_held.drop(name, meta["id"])
                    gate_held.log_run(name, "re-gated", files, "superseded: its files changed on my code since it "
                                      "was held, and a later gate checks them", held=meta["id"], result="dropped")
                    log(f"{name}: held code change {meta['id']} (on its code) dropped: its files changed since")
                    _tell(name, root, "held code change superseded",
                          f"re-gate: superseded — my change to {', '.join(files)}, held on my code at {when}, has "
                          "changed since; what my code holds now is gated like any change.")
                    continue
                if meta.get("on_code"):
                    before = _snapshot(root, gate_held.base_code(name, meta, approved))
                    log(f"{name}: re-gating held code change {meta['id']} where it stands on its code: {files}")
                    out = {}
                    settled = _settle(name, root, "re-gate", before, [], (), regating=meta, outcome=out)
                    if out.get("gave_way"):          # whatever its commit did: still held, and still unchecked
                        break
                    if not settled:
                        _commit_failed_at_regate(name, root, meta, files)
                        break
                    result, held_text = out.get("result", ""), _regate_text(meta, files, when, out)
                    if result in ("kept", "candidate-failed", "dropped") or not result:
                        gate_held.drop(name, meta["id"])
                    subject = f"held code change re-gated: {result or 'nothing to do'}"
                    if result == "candidate-failed" or result == "dropped" and not out.get("on_code"):
                        _held_undone(name, root, subject, held_text, meta, out)
                    else:
                        _tell(name, root, subject, held_text)
                    if result in ("held", "dropped"):
                        break
                    continue
                if (moved := gate_held.applies(meta, approved)):
                    patch = _held_patch(name, meta)
                    gate_held.drop(name, meta["id"])
                    gate_held.log_run(name, "re-gated", files, f"no longer applies: {', '.join(moved)} changed since "
                                      "it was held", held=meta["id"], result="dropped")
                    log(f"{name}: held code change {meta['id']} dropped: no longer applies ({', '.join(moved)} changed)")
                    _held_undone(name, root, "held code change dropped (no longer applies)",
                          f"re-gate: dropped — my change to {', '.join(files)}, held at {when} because the gate's "
                          f"baseline was red, no longer applies: {', '.join(moved)} changed since. Nothing of it was "
                          f"put back. What it changed is in the patch below, if I still want it.\n\n```diff\n"
                          + patch + "```",
                          # what the code came to hold by another way is not missing
                          {**meta, "replies": [[p for p in part if p not in gate_held.there(meta, approved)]
                                               for part in meta.get("replies") or ([], [])]},
                          because="It no longer fits its code, so")
                    continue
                before = _snapshot(root, approved)
                gate_held.apply(name, root, meta)
                log(f"{name}: re-gating held code change {meta['id']}: {files}")
                out: dict = {}
                settled = _settle(name, root, "re-gate", before, [], (), regating=meta, outcome=out)
                if out.get("gave_way"):              # a reply to the operator came: all of them again when idle
                    break
                if not settled:
                    _commit_failed_at_regate(name, root, meta, files)
                    break
                result = out.get("result", "")
                failing = "".join(f"\n- {n}" for n in out.get("failing") or [])
                text = {
                    "kept": f"re-gated: kept — my change to {', '.join(files)}, held at {when}, passed the gate on "
                            "the green baseline and is committed.",
                    "candidate-failed": f"re-gated: failed — my change to {', '.join(files)}, held at {when}, was "
                                        f"gated again on the green baseline and a check of it fails ({out.get('why')}); "
                                        "it was reverted and is no longer held."
                                        + (f" What I wrote is in {out['mine']}." if out.get("mine") else "")
                                        + (f"\n\nFailing:{failing}" if failing else ""),
                    "held": f"re-gated: still held — the gate's baseline is red again ({out.get('why')}); my change to "
                            f"{', '.join(files)} stays held and is tried again after the next green warm-up."
                            + (f"\n\nFailing:{failing}" if failing else ""),
                    "dropped": f"re-gated: dropped — my change to {', '.join(files)}, held at {when}, found the "
                               f"gate's baseline red {gate_held.TRIES} times ({out.get('why')}); it is no longer held."
                               + (f" What I wrote is in {out['mine']}." if out.get("mine") else "")
                               + (f"\n\nFailing:{failing}" if failing else ""),
                }.get(result)
                if text is None:   # nothing gated (the files already as held): it is done either way
                    gate_held.drop(name, meta["id"])
                    gate_held.log_run(name, "re-gated", files, "nothing to gate: the code already holds it",
                                      held=meta["id"], result="dropped")
                    text = (f"re-gated: nothing to do — my change to {', '.join(files)}, held at {when}, is already "
                            "in my code; it is no longer held.")
                elif result in ("kept", "candidate-failed"):
                    gate_held.drop(name, meta["id"])
                subject = f"held code change re-gated: {result or 'nothing to do'}"
                if result in ("candidate-failed", "dropped"):
                    _held_undone(name, root, subject, text, meta, out)
                else:
                    _tell(name, root, subject, text)
                if result in ("held", "dropped"):   # the baseline is red again: the others wait, their tries unspent
                    break
    except Busy:
        log(f"{name}: held code changes not re-gated now: busy ({busy_with(name) or 'a run'}); tried when idle")
        return False
    except RunRefused as e:
        _refused(name, e)
    return True


def _commit_failed_at_regate(name: str, root: Path, meta: dict, files: list[str]) -> None:
    """A re-gate whose commit failed (core.commit_state logged git's error): the change stays held, never reported
    kept, and is tried again after the next green warm-up (Codex review of #243)."""
    from . import gate_held
    gate_held.tried(name, meta)
    log(f"{name}: held code change {meta['id']} re-gated but its commit FAILED: still held")
    _tell(name, root, "held code change not committed",
          f"re-gate: my change to {', '.join(files)} could not be committed (the supervisor log has git's error); "
          "it stays held and is tried again after the next green warm-up.")


def _regate_text(meta: dict, files: list[str], when: str, out: dict) -> str:
    """What the instance is told of an on_code held change's re-gate (#243)."""
    from . import gate_held
    failing = "".join(f"\n- {n}" for n in out.get("failing") or [])
    return {
        "kept": f"re-gated: kept — my change to {', '.join(files)}, held on my code at {when}, passed the gate and is "
                "committed.",
        "candidate-failed": f"re-gated: failed — my change to {', '.join(files)}, held on my code at {when}, was gated "
                            f"again and a check of it fails ({out.get('why')}); it was put back to what it was before "
                            "and is no longer held." + (f" What I wrote is in {out['mine']}." if out.get("mine") else "")
                            + (f"\n\nFailing:{failing}" if failing else ""),
        "held": f"re-gated: still held — {out.get('why')}; my change to {', '.join(files)} "
                + ("stays on my code" if out.get("on_code")
                   else "was taken off my code and stays held") + " and is tried again after the next green warm-up."
                + (f"\n\nFailing:{failing}" if failing else ""),
        "dropped": f"re-gated: no longer held — my change to {', '.join(files)}, held at {when}, found the gate's "
                   f"baseline red {gate_held.TRIES} times ({out.get('why')})"
                   + ("; it is still on my code, and my next run gates it like any change."
                      if out.get("on_code") else "; it is off my code.")
                   + (f"\n\nFailing:{failing}" if failing else ""),
    }.get(out.get("result", ""), f"re-gated: nothing to do — my change to {', '.join(files)}, held at {when}, is "
                                 "already in my code; it is no longer held.")


def _held_patch(name: str, meta: dict) -> str:
    from . import gate_held
    try:
        text = (SUP_DIR / gate_held.HELD / name / meta["id"] / "candidate.patch").read_text(errors="replace")
    except OSError:
        return "(the patch could not be read)\n"
    return text[:4000] + ("\n[… cut]\n" if len(text) > 4000 else "")


def regate_all() -> int:
    """`shaft gate regate`: every instance's held changes, re-gated (regate_held). 0."""
    from . import gate_held
    for name in gate_held.waiting():
        try:
            regate_held(name)
        except Exception as e:   # one instance's trouble never keeps another's held changes waiting
            log(f"{name}: re-gating its held code changes FAILED: {type(e).__name__}: {e}")
    return 0


def _keep_rejected(name: str, folder: Path, code: dict[str, bytes], paths: list[str]) -> str:
    """Copy the bytes the gate is about to put back into `folder` (the supervisor's; the instance never reads it):
    code that was not a run's own may be the operator's. Returns the folder, or "" if nothing was there to keep."""
    there = [p for p in paths if p in code]
    try:
        for p in there:
            target = folder / p
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(code[p], gate.Link):   # a link: what it pointed to, as text, never the link
                target.with_name(target.name + ".link").write_text(code[p].target + "\n")
            elif isinstance(code[p], gate.Invalid):
                target.with_name(target.name + ".invalid").write_text(code[p].why + "\n")
            else:
                target.write_bytes(code[p])
    except OSError as e:                     # not kept: then not put back either, so nothing is lost
        raise RunRefused(f"the code the gate rejected could not be kept in {folder} ({e}); it was not put back: "
                         f"{', '.join(there)}") from None
    return str(folder) if there else ""


REVERTED = "notes/reverted"   # in the instance's own folder: a reverted change's files, as the instance wrote them


def _keep_for_instance(root: Path, code: dict, paths: list[str]) -> tuple[str, str]:
    """Copy what the gate is about to put back into the instance's own notes/reverted/<stamp>/, so the instance can
    read what it lost: a revert before any commit leaves no history (tundra, 2026-10-27: a failing test file it was
    building from was gone). notes/ is mind, not code: the copy is committed to its mind store and never gated or
    run. Every write goes through the no-link descriptors (safe_write*). Best effort, unlike _keep_rejected: a copy
    that cannot be made (a link the instance put in the way, a full disk) never stops the revert. Returns (the
    folder, relative to the instance, or ""; why no copy was made, or "")."""
    there = [p for p in paths if p in code]
    if not there:
        return "", ""
    rel = f"{REVERTED}/{datetime.now():%Y%m%d-%H%M%S-%f}"
    try:
        for p in there:
            v = code[p]
            if isinstance(v, gate.Link):          # a link: what it pointed to, as text, never the link
                safe_write(root, f"{rel}/{p}.link", v.target + "\n")
            elif isinstance(v, gate.Invalid):
                safe_write(root, f"{rel}/{p}.invalid", v.why + "\n")
            else:
                safe_write_bytes(root, f"{rel}/{p}", v, exclusive=True)
    except (OSError, UnsafePath) as e:
        return "", f"{type(e).__name__}: {e}"
    return rel + "/", ""


def _put_back(name: str, root: Path, approved: dict, paths: list[str]) -> None:
    """gate.restore, then a fresh read of every path it put back: nothing runs on code that is not the approved code
    (RunRefused, logged as "run refused": an alert on the panel). Codex's final review: restore gave up silently on
    a folder replaced by a link, nothing checked, and the next run launched what the link pointed to."""
    try:
        gate.restore(root, approved, paths)
        bad = gate.unrestored(root, approved, paths)
    except gate.RestoreFailed as e:
        raise RunRefused(f"its code could not be put back as approved: {e}") from None
    if bad:
        raise RunRefused(f"its code is not back as approved after a restore: {', '.join(bad)}")


def _check_kept(name: str, root: Path, gated: dict | None, kept: list[str]) -> None:
    """The kept code as the gate checked it, on disk too: a file written after the gate's snapshot (by a process that
    escaped the run) was committed as gated (commit_state) and is put back as gated here, loudly; nothing runs on
    what was slipped in (_put_back refuses the run if it cannot be put back)."""
    if not gated:
        return
    code = [p for p in kept if Path(p).parts[0] in gate.CODE_PATHS]
    drift = gate.unrestored(root, gated, code)
    if not drift:
        return
    log(f"{name}: FAILED check: {', '.join(drift)} written after the gate checked them — committed and put back as "
        "gated")
    journal_note(root, "Supervisor: code written after the gate",
                 "After the gate checked my code, " + ", ".join(drift) + " changed on disk (something still running "
                 "wrote it). What was committed is what the gate checked, and the file is put back to that.")
    _put_back(name, root, gated, drift)


def _record_approved(name: str, root: Path, code: dict[str, bytes]) -> None:
    """The settled code as the instance's approved code (baseline.py), for the next run's _reconcile."""
    from . import baseline
    try:
        baseline.write(name, root, code)
    except (Exception, SystemExit) as e:   # the next run gates what differs from the older record: logged, not fatal
        log(f"{name}: FAILED to record its approved code ({type(e).__name__}: {e}); the next run checks against "
            "the record before")


def _too_big_to_check(name: str, root: Path, before: dict | None, config_writes, why: str) -> None:
    """The gate fails closed when the code is too big to snapshot (core.Budget): no change of the run is checked, so
    none is kept — the files it began with go back, its set_config lines are undone, and the instance is told. What
    it added stays on disk, uncommitted, until its code is small enough to check again."""
    if before:
        _put_back(name, root, before, sorted(before))
    back = gate.revert_config(root, list(config_writes))
    log(f"{name}: code too big to check, nothing of this run's code kept: {why}")
    journal_note(root, "Supervisor: code change not checked",
                 f"My code (shaft/, tests/, plugins/, …) is too big for the gate to check ({why}; the bounds are "
                 "SHAFT_SNAPSHOT_MAX_MB, SHAFT_TREE_MAX_FILES and SHAFT_TREE_MAX_DEPTH), so none of this run's code "
                 "changes was checked or kept: the files it began with are back"
                 + (f", and my config.env lines ({', '.join(back)}) are undone" if back else "")
                 + ". Anything new stays uncommitted until my code is small enough to check.")


def _commit_outside_config(name: str, root: Path, writes: list[dict]) -> None:
    """config.env as changed from outside the instance — by the operator, who may edit it at any time, even
    mid-run — committed on its own, before the run's commit: never presented as the instance's change, and
    never undone with one of its changes on probation. `writes` are the instance's lines still in the file."""
    from .core import config_values
    try:
        text = safe_read(root, "config.env")
    except (OSError, UnsafePath):
        return
    outside, _ = gate.config_without(text, writes)
    head = git_wt(root, "show", "HEAD:config.env", check=False)
    if head.returncode == 0 and head.stdout == outside:
        return
    try:
        if [p for p in git_wt(root, "diff", "--cached", "--name-only", "-z").stdout.split("\0") if p]:
            log(f"{name}: config.env changed from outside, not committed: other changes are staged")
            return
        was, now = config_values(head.stdout if head.returncode == 0 else ""), config_values(outside)
        diff = [f"- {k}: {was.get(k, '(not set)')} -> {now.get(k, '(not set)')}"
                for k in sorted(was.keys() | now.keys()) if was.get(k) != now.get(k)]
        blob = git_wt(root, "hash-object", "-w", "--stdin", input=outside).stdout.strip()
        git_wt(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},config.env")
        git_wt(root, "-c", "user.name=SHAFT supervisor", "-c", "user.email=supervisor@shaft.localhost", "commit",
               "-q", "-m", f"{name}: config.env changed from outside the instance\n\nNot the instance's change (it "
               "sets config.env only through set_config): the operator's.\n" + "\n".join(diff or ["- (comments)"]))
    except subprocess.CalledProcessError as e:
        log(f"{name}: could not commit config.env changed from outside: {(e.stderr or e.stdout or '').strip()}")
        return
    log(f"{name}: committed config.env changed from outside the instance: {diff}")


def _commit_outside_drive(name: str, root: Path) -> None:
    """drive.md (what the instance is for) as the operator left it, committed on its own: only they
    write it (the sandbox denies the instance), so any difference from HEAD is theirs. Uncommitted, it would stop
    `shaft update` (dirty worktree) and ride along in the instance's next commit as if it were its change. The
    instance is told in its journal: what it believes about its purpose may now be out of date."""
    path = root / "drive.md"
    if path.is_symlink() or path.is_dir():
        return
    drive = lambda: safe_read(root, "drive.md", "", errors="replace").strip()   # noqa: E731 — never through a link
    if not git_wt(root, "status", "--porcelain", "--untracked-files=all", "--", "drive.md").stdout.strip():
        return
    try:
        if [p for p in git_wt(root, "diff", "--cached", "--name-only", "-z").stdout.split("\0") if p]:
            log(f"{name}: drive.md changed from outside, not committed: other changes are staged")
            return
        git_wt(root, "add", "-A", "--", "drive.md")
        gone = not path.exists()
        git_wt(root, "-c", "user.name=SHAFT supervisor", "-c", "user.email=supervisor@shaft.localhost", "commit",
               "-q", "-m", f"{name}: drive.md changed by the operator\n\nNot the instance's change (its sandbox cannot "
               "write drive.md). " + ("Removed: the default drive applies." if gone else "Its drive is now:\n\n"
                                      + drive()), "--", "drive.md")
    except subprocess.CalledProcessError as e:
        log(f"{name}: could not commit drive.md changed from outside: {(e.stderr or e.stdout or '').strip()}")
        return
    journal_note(root, "My drive was changed by the operator",
                 ("The operator removed my drive.md: I am back to the drive every SHAFT instance starts with."
                  if gone else "The operator set what I am for (drive.md, in my system prompt from now on):\n\n"
                  + drive())
                 + "\n\nWhat my self-model and goals say about my purpose may now be out of date.")
    log(f"{name}: committed drive.md changed by the operator")


def _access(name: str) -> tuple | None:
    """What a process started now would keep of what the operator lets the instance use: the supervisor's credentials,
    the tools switched off, the shared folders and which it may change (Broker.access). None when that cannot be read: never equal, so a kept
    process ends, and the launch of the next one says why."""
    try:
        off, folders, writable = core.tool_access(name)
        return secrets_env(), off, folders, {l for l in writable if folders[l].is_dir()
                                                 and not core.leads_elsewhere(folders[l]) and not core.write_refused(folders[l])}
    except (OSError, ValueError):
        return None


def _end_calls(name: str, root: Path, broker) -> None:
    """Before a settle: nothing the reply or run asked its broker for goes on writing under it (Broker.end_calls). The
    settle follows whatever happens here. What a command put in a session of its own is not looked for: that search can
    take half a minute (kill.end_left_in), and the operator's next message is waiting."""
    wait_if_stopping()
    try:
        broker.stop_calls()                          # what may take seconds, before the lock
        _telling.append(name)                        # before they are taken: end_all_runs finds them, or this
        try:
            if left := broker.end_calls():
                log(f"{name}: {len(left)} call(s) still running when the reply or run that asked for them ended, so stopped")
                _tell_stopped(root, left, "when what I was doing ended")
        finally:
            _telling.remove(name)
    except Exception as e:
        log(f"{name}: ending what the reply or run left running failed ({type(e).__name__}: {e})")
    wait_if_stopping()


def _tell_stopped(root: Path, left: list[str], when: str) -> None:
    journal_note(root, "Supervisor: stopped with my reply or run", f"This was still going {when}, so it was stopped: "
                 f"{', '.join(left)}. It may have done part of its work, or all of it. Before I run it again I check what "
                 "it had already done: something it sent, posted or changed elsewhere would be done twice. Files a "
                 "command had already written are kept and checked with the rest.")


class Turn:
    """The instance, held for one reply of an open conversation: `with turn():` takes the run lock
    (waiting for another run if needed), and on leaving checks and commits what the reply changed. `shared` (the API's
    warm sessions): it may run beside the API's replies to other threads, with the rules of a typed one (run_lock,
    _run): a Co-work turn queued behind another thread waited 155 of its 189 s (2026-12-18)."""

    def __init__(self, name: str, root: Path, kind: str, shared: bool = False):
        self.name, self.root, self.kind, self.shared = name, root, kind, shared
        self.unsettled = False                   # a shared turn begun and not settled yet (_unsettled)
        self.broker: Broker | None = None
        self.held: ExitStack | None = None
        self.writer = None                       # of the instance's documents (doc_lead), while it is held
        self.ok = True                           # whether the reply came to its own end: whoever drives it says when not

    def begin(self, on_wait=None) -> None:
        if self.held:
            return
        stack = ExitStack()
        lock = partial(run_lock, self.name, kind=self.kind, shared=self.shared,
                       join_if=lambda: _may_join(self.name, self.root))
        reply = stack.enter_context(Reply(self.name, self.kind))   # a running cycle pauses for it, and resumes after it
        try:
            try:
                stack.enter_context(lock(wait=False))
            except Busy:
                holder = busy_with(self.name) or "another run"
                if not holder.startswith(("talk", "api", MEASURING, *PAUSABLE)):
                    request_yield([self.name])   # anything else wraps up at its next turn; a cycle is paused instead,
                                                 # a measurement lends the instance
                if on_wait:
                    on_wait(holder)
                stack.enter_context(lock(wait=True))
        except BaseException:
            stack.close()                        # interrupted while waiting: no reply wants the instance any more
            raise
        self._begin_held(stack)
        reply.served()

    def try_begin_warm(self, talk_id: str, waits=lambda: False, yields=lambda: False) -> None:
        """Take an idle instance for a warm-up, without registering a Reply that would pause a cycle. `waits()`: whether
        to go on waiting for a busy one (a conversation the operator is having aloud already pauses its cycle, and
        api.beside_cycle has it go on beside a typed preparation). `yields()`: whether a real reply came meanwhile, which
        then has the instance instead."""
        while True:
            stack = ExitStack()
            try:
                stack.enter_context(run_lock(self.name, wait=False, kind=f"api-warm:{talk_id}"))
                if not yields():
                    break
                stack.close()
                raise Busy(self.name)
            except Busy:
                stack.close()
                if not waits():
                    raise
                time.sleep(WARM_POLL_S)
        self._begin_held(stack)

    def _begin_held(self, stack: ExitStack) -> None:
        try:
            if self.broker and not self.shared:  # a terminal talk's next reply: its process is the whole talk, never replaced
                if self.broker.access != _access(self.name):
                    raise RunRefused("what it may use changed since this talk began: start the talk again")
                self.broker.new_reply()
            with settling(self.name) if self.shared else nullcontext():   # as _run: never beside another's settle
                others = self.shared and _unsettled.get(self.name, 0) > 0 or alongside.active(self.name)
                approved = _reconcile(self.name, self.root, **({"settle": False} if others else {}))
                self.before = _snapshot(self.root, approved)
                if self.shared:
                    _unsettled_reply(self.name, self, self.before)
        except RunRefused as e:
            stack.close()
            _refused(self.name, e)
            raise
        except BaseException:
            stack.close()
            raise
        self.held = stack
        from . import doc_lead
        self.writer, self.ok = doc_lead.writer(self.name), True
        self.handoffs_seen = len(self.broker.handoffs) if self.broker else 0
        self.config_seen = len(self.broker.config_writes) if self.broker else 0

    def end(self) -> None:
        if not self.held:
            return
        # The checks must finish: a Ctrl-C during the gate's tests (the talk client only intercepts it while a
        # reply streams) aborted them halfway — no revert, no commit, and an instance's broken plugin stayed
        # in its folder, blocking its updates (2026-10-13). So Ctrl-C is ignored until they are done.
        main = threading.current_thread() is threading.main_thread()
        old = signal.signal(signal.SIGINT, signal.SIG_IGN) if main else None
        try:
            if self.broker:
                _end_calls(self.name, self.root, self.broker)
            if self.writer:
                self.writer.end(self.ok)
            handoffs = self.broker.handoffs[self.handoffs_seen:] if self.broker else []
            configured = self.broker.config_writes[self.config_seen:] if self.broker else []
            if self.before.get("borrowed") and _left_to_cycle(self.name, configured):
                return       # a typed reply made ready in a cycle's place: what there is to commit is the cycle's, half done
            if self.shared:
                with settling(self.name):
                    _settle_shared(self.name, self, partial(_settle, self.name, self.root, self.kind, self.before,
                                                            handoffs), configured)
            elif alongside.active(self.name) and _left_to_cycle(self.name, configured):
                _settle(self.name, self.root, self.kind, self.before, handoffs, [], defer_code=True)
            else:
                _settle(self.name, self.root, self.kind, self.before, handoffs, configured)
        finally:
            self.release()
            if old is not None:
                signal.signal(signal.SIGINT, old)

    def release(self) -> None:
        """Let go of the instance, settled or not."""
        try:
            if self.writer:
                self.writer.end(False)           # nothing, once it was ended
                self.writer = None
            if self.unsettled:                   # ended before its settle: the others no longer wait for it
                _leave_unsettled(self.name, self.root, self)
        finally:
            if self.held:
                self.held.close()
                self.held = None

    @contextmanager
    def __call__(self, on_wait=None):
        self.begin(on_wait)
        try:
            yield
        except BaseException:
            self.ok = False
            raise
        finally:
            self.end()


def run_conversation(name: str, kind: str, agent_args: list[str], talk_id: str, driver) -> int:
    """A conversation whose agent process stays up between messages (the terminal client).

    It is registered as open for its whole length, but holds the instance only while it works:
    driver(proc, turn) wraps each reply in `with turn():`. The process starts holding the lock
    (its start-up reads my state), and the driver's first `with turn():` — waiting for the agent
    to be ready — releases it."""
    if not (PROJECT / ".git").exists():
        print(f"{PROJECT} is not a git repository; the supervisor needs one to record changes.", file=sys.stderr)
        return 2
    root = instance_root(name)
    saved: dict = {}
    try:
        _trap_runs(saved)
        with Presence(name, talk_id, kind):
            return _conversation(name, root, kind, agent_args, talk_id, driver)
    except core.Restarting as e:
        print(f"{name}: {e}", file=sys.stderr)
        return 1
    except RunRefused as e:                      # includes profile refusal at launch or settlement
        return _refused(name, e)
    finally:
        for s, handler in saved.items():
            signal.signal(s, handler)


def _conversation(name: str, root: Path, kind: str, agent_args: list[str], talk_id: str, driver) -> int:
    turn = Turn(name, root, kind)
    turn.begin()
    try:
        return _talked(turn, name, root, kind, agent_args, talk_id, driver)
    finally:
        turn.release()                           # nothing, once the last reply was checked


def _talked(turn: Turn, name: str, root: Path, kind: str, agent_args: list[str], talk_id: str, driver) -> int:
    log(f"{name}: start {kind} {talk_id} {describe_knobs()}")
    try:
        broker, cmd, env = _launch(name, root, kind, agent_args, None, turn.before.get("code"))
    except BaseException:
        turn.release()
        raise
    turn.broker = broker
    broker.reply_in(talk_id)   # record_order: an order heard in this conversation names it as its source
    try:
        proc = _popen(cmd, root, env)
        try:
            driver(proc, turn)
        finally:
            _finish(proc, root)   # its processes gone before the last reply is checked (B9)
            turn.end()
        code = proc.returncode
    except KeyboardInterrupt:
        code = 130
    finally:
        try:
            broker.stop()
        finally:
            if env.get("SHAFT_CODE_ROOT"):
                protected.remove(Path(env["SHAFT_CODE_ROOT"]))
    log(f"{name}: end {kind} {talk_id} exit={code} broker_calls={broker.counts or {}}")
    return code


# -- a warm conversation: one agent process kept between the replies of an API conversation ----------
WARM_DONE = "request_done"   # the agent's end of one reply in `answer --loop` (template talk.answer_loop)
# The word an agent's code has when it prepares a typed reply without a model call (template talk.PREPARES_TYPED). An
# older one opens a model session at every preparation: it gets none for typing.
TYPED_PREPARE = b"prepares_typed"
# The word of an agent's code that knows a cycle may be at work beside a typed reply (template background.BESIDE_TYPED):
# it leaves the cycle its messages and never writes over what the other run wrote. An older one's cycle pauses.
BESIDE_TYPED = b"beside_typed"
WARM_TAKEN = "request_taken"  # the agent has read the request: from here on a Stop reaches the reply
WARM_STOP_GRACE_S = 15       # a stopped reply must say it is done within this, or its process is ended
WARM_POLL_S = 0.2            # how often a preparation looks whether the instance is free
WARM_TAKEN_S = 3             # an agent whose code has no such word: a Stop goes at its first event, or after this
WARM_PREPARE_GRACE_S = 3     # how long a reply waits for the preparation made for it, before it is stopped
WARM_PREPARE_MAX_S = 60      # a typed preparation holds the instance: past this it is stopped, whoever waits
WARM_END_S = 5               # how long a quiet process has to leave on its own (EOF on stdin) before its group is ended


def knows_beside(name: str) -> bool:
    """Whether the instance's code is made for a typed reply and a cycle at once. Its template is merged while it is idle,
    so a running cycle has it too. Both the approved code and what is on disk must say so: a run may start from either (a
    held change waits on the code), and an edit not tested yet is not enough."""
    from . import baseline
    try:
        root, path = instance_root(name), "shaft/background.py"
        return (BESIDE_TYPED.decode() in safe_read(root, path, "", errors="replace")
                and BESIDE_TYPED in (baseline.approved_file(name, root, path) or b""))
    except (Exception, SystemExit) as e:      # instance_root ends for a name it does not know; its cycle then pauses
        log(f"{name}: its approved code could not be read, so its cycle pauses for this reply: {type(e).__name__}: {e}")
        return False


class Warm:
    """An API conversation whose agent process stays up between replies, as a terminal talk's does.
    The process, its broker — and the broker's model channel, so a Codex session is kept — and the
    agent's own caches (its memory index) live from one reply to the next, instead of a fresh sandboxed run for each.

    It holds the instance only while it replies: each reply is one Turn (the Reply presence, the run lock, _reconcile;
    on leaving, the checks and the commit), so cycles run in the pauses exactly as with a terminal talk, and nothing is
    held between replies. The broker's call budget is a run's, so it starts again at each reply.

    A reply never runs on stale code, config or access: when the approved code (_reconcile, at the reply's start),
    config.env or what the operator lets the instance use (access_changed) differ from what the process started from —
    a cycle in the pause kept a code change, `shaft update` merged the template, the operator changed a setting, switched
    a tool off or stopped sharing a folder — the process is ended and a new one started for that reply, under the
    same hold. One that ended (killed, crashed, stopped) is started again the same way.

    While its process lives it is registered (SUP_DIR/warm/<name>/<talk id>[-typed].<agent pid>, held by this process), so
    another process can end it while it is quiet (end_warm: `shaft update`, `shaft delete`). `shaft kill` stops it as
    any process of the instance (kill.targets: its parent is a supervisor process), and a stopped API ends it with
    every run of its own (end_all_runs: the agent is tracked in _LIVE)."""

    CLOSED = "closed"   # reply(): the session was ended before it took the reply; ask a new one
    BUSY = "busy"       # a warm-up gives way to a session or instance already in use
    UNSUPPORTED = "unsupported"
    ALREADY = "already"  # a live process has already taken a request

    def __init__(self, name: str, kind: str, agent_args: list[str], talk_id: str, model: dict | None = None):
        self.name, self.kind, self.agent_args, self.talk_id = name, kind, list(agent_args), talk_id
        self.model = model                    # the operator's pick for this chat (chatmodel); None: config.env's
        self.root = instance_root(name)
        self.turn = Turn(name, self.root, kind, shared=True)
        self.lock = threading.Lock()          # one reply at a time; ending waits for none
        self._sig = threading.Lock()          # a Stop reaches only the reply it was meant for
        self.proc = self.broker = self.env = self.presence = None
        self.code = self.config = None        # what the running process started from
        self.events: queue.Queue | None = None
        self.err: list[str] = []
        self.current = None                   # the reply running now (its token)
        self.stop_preparing = None            # stops the preparation running now; None while none does
        self.wanted = 0                       # replies waiting for this session: a preparation then waits for nothing
        self.stopped_at: float | None = None  # when its Stop came
        self.requests = 0                     # requests written so far: each one's number
        self.sent_at: float | None = None     # when the running one was in the pipe; None: not yet
        self.says_taken = False               # the running process's code has WARM_TAKEN
        self.taken = self.signalled = False   # the agent has it; its Stop was delivered
        self.last = time.monotonic()          # when its last reply ended (or it was made)
        self.closed = False
        self.started = 0                      # processes started so far
        self.prepared_at: float | None = None  # a finished typed preparation, consumed by the first reply
        self.typed = False
        self.lent = False                     # its process was made ready in a cycle's place, and no reply has used it
        self.idle_s: int | None = None        # typed or Co-work, else the voice default

    # -- what the API asks ----------------------------------------------------------------------------------------
    def busy(self) -> bool:
        """A reply is running or about to: never ended from outside then."""
        return self.lock.locked()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stderr_tail(self) -> str:
        return "".join(self.err)[-800:].strip()

    def reply(self, request: dict, on_event, on_start=None, on_wait=None, cancelled=lambda: False):
        """One reply: `request` is written to the agent as one line, and each event it writes is passed to on_event
        until its request_done. on_start(stop) is called once the process has the instance and before it reads the
        request; stop() interrupts this reply (the client left) and nothing else, whenever it comes: a request not written
        yet is not sent, and one the agent has not read yet is interrupted once it has (_stop_taken). Returns None when the reply ended
        and the process is still up for the next, its exit code when the process ended, REFUSED when the run could
        not start (its code could not be checked), Warm.CLOSED when the session was ended before taking it.
        For a warm request, returns Warm.BUSY if either lock is held, or Warm.ALREADY if the process is alive and the
        request brings no `text` (words being spoken now, to prepare for), `changed` history or `again`. While
        `on_wait()` is true it waits for a busy instance, but never past a reply to this conversation."""
        warming = request.get("type") == "warm"
        waited = time.monotonic()
        if not warming:
            self.wanted += 1
        try:
            return self._reply(request, on_event, on_start, on_wait, cancelled, warming, waited)
        finally:
            if not warming:
                self.wanted -= 1

    def _reply(self, request, on_event, on_start, on_wait, cancelled, warming, waited):
        asked = None                                # the preparation stopped for this reply
        while not self.lock.acquire(timeout=0 if warming else 0.5):
            if warming:
                return Warm.BUSY
            if cancelled():
                return None
            # What a preparation does the reply would do itself, so it may finish; one that hangs (the embedding service)
            # must not hold the reply it is for.
            stop, over = self.stop_preparing, time.monotonic() - waited > WARM_PREPARE_GRACE_S
            if stop and over and stop is not asked:
                asked = stop                        # never cleared here: by now it may be the next preparation's
                log(f"{self.name}: warm {self.talk_id}: its preparation is stopped, a reply waits for it")
                stop()
        try:
            if self.closed:
                return Warm.CLOSED
            if cancelled():
                return None
            try:
                if warming:
                    if self.alive() and not self.access_changed() and not (request.get("text") or request.get("again") or request.get("changed")):
                        if self.typed:
                            self.last = time.monotonic()
                        return Warm.ALREADY
                    key = "typed:" + self.talk_id if self.typed else self.talk_id
                    self.turn.try_begin_warm(key, lambda: not self.wanted and not self.closed
                                             and not cancelled() and on_wait is not None and on_wait(),
                                             yields=lambda: self.typed and (self.wanted > 0 or bool(replying(self.name))))
                else:
                    self.turn.begin(on_wait)
            except Busy:
                if warming:
                    return Warm.BUSY
                raise
            except RunRefused:                      # Turn.begin said it (_refused)
                return REFUSED
            token, prepared = object(), False
            self.turn.ok = False                    # until its request_done came and nobody stopped it
            try:
                if warming and self.typed:
                    self.turn.before["borrowed"] = alongside.preparing_here(self.name)   # from a cycle (Turn.end)
                    talk = (self.turn.before.get("code") or {}).get("shaft/talk.py")
                    if not isinstance(talk, bytes) or TYPED_PREPARE not in talk:
                        self.turn.release()
                        return Warm.UNSUPPORTED
                if self.typed and self.started and not self.alive():
                    return Warm.CLOSED
                if self.proc is not None and not self._current():
                    self._end_process("it is stale" if self.alive() else "it had ended")
                if self.proc is None:
                    self.lent = bool(self.turn.before.get("borrowed"))
                    self._start()
                    self.prepared_at = None
                # A reply's limits are a run's. Spoken too, one failure of the plan is not the whole conversation's,
                # but nobody waits again in silence for one that hangs.
                self.broker.new_reply(retry_plan=True, after_hang=self.typed)
                if self.model:
                    self.model.pop("fallback", None)              # an earlier reply's: this one asks the plan again
                with self._sig:
                    self.current, self.stopped_at, self.sent_at = token, None, None
                    self.taken = self.signalled = False

                def stop() -> None:
                    with self._sig:
                        if self.current is token and self.stopped_at is None:
                            self.stopped_at = time.monotonic()
                            self._stop_taken()
                self.stop_preparing = stop if warming else None
                if on_start:
                    on_start(stop)
                with self._sig:                     # a Stop up to here, before `stop` was known too: nothing to interrupt
                    if self.stopped_at is not None or cancelled():
                        return None
                    self.requests += 1
                    if not warming:
                        self.lent = False           # a reply uses it from here on; one given up before this has not
                try:
                    if self.typed and warming:
                        failed = []                     # the agent says an error and goes on: it is not ready then

                        def watched(ev: dict) -> None:
                            failed.extend(["error"] if ev.get("type") == "error" else [])
                            on_event(ev)
                        code = self._typed_reply(request, watched, WARM_PREPARE_MAX_S)
                        prepared = code is None and not failed        # its request_done came
                        self.turn.ok = prepared and self.stopped_at is None
                        return code
                    wrong = []

                    def heard(ev: dict) -> None:
                        wrong.extend([1] if ev.get("type") == "error" else [])
                        on_event(ev)
                    code = (self._typed_reply(request, heard, CYCLE_TIMEOUT_S) if self.typed
                            else self._exchange(request, heard))
                    self.turn.ok = code is None and self.stopped_at is None and not wrong
                    return code
                except BaseException:               # its agent is still replying: the next reply would read this one's
                    try:                            # events, and end at its request_done
                        self._end_process("its reply failed")
                    except Exception as e:          # said here: what is raised is why the reply failed
                        with contextlib.suppress(Exception):
                            log(f"{self.name}: warm {self.talk_id}: its failed reply's clean-up FAILED: "
                                f"{type(e).__name__}: {e}")
                    raise
            except RunRefused as e:                 # at launch: nothing ran, nothing to check (as _conversation)
                if self.proc is None:
                    self.turn.release()
                return _refused(self.name, e)
            finally:
                self.stop_preparing = None
                with self._sig:
                    self.current = None
                try:
                    if self.proc is not None and self.proc.poll() is not None:
                        self._end_process("it ended")   # its processes gone before the reply is checked (B9)
                finally:                            # whatever the clean-up met, the instance is let go
                    self._forget_status()
                    self.turn.end()
                    self.last = time.monotonic()
                    if prepared and self.alive() and self.stopped_at is None:
                        self.prepared_at = self.last
        finally:
            self.lock.release()

    def close(self, why: str, wait: bool = True, still=lambda: True) -> bool:
        """End the session: its process, broker, code copy and registration. Never under a reply: with `wait` False a
        session that is replying is left as it is (False); with it, the reply is waited for, a preparation stopped: it
        is for a session that is over, and one that hangs would hold the reply its caller is about to make. `still()`:
        asked once no reply can take it, whether there is reason to end it yet (False: left as it is)."""
        while not self.lock.acquire(timeout=0.5 if wait else 0):
            if not wait:
                return False
            if stop := self.stop_preparing:
                stop()
        try:
            if not still():
                return False
            self.closed = True
            self._end_process(why)
        finally:
            self.lock.release()
        return True

    # -- inside -------------------------------------------------------------------------------------------------------
    def _exchange(self, request, on_event):
        if not self._send(json.dumps({**request, "request": self.requests}) + "\n"):
            return self.proc_code
        try:
            return self._pump(on_event)
        finally:
            _note_fallback(self.model, self.broker)

    def _typed_reply(self, request, on_event, budget: int):
        """Bound each reply as in _run. A sent request to an older agent has no reliable acknowledgement:
        never replay it. A timeout or Stop has spent this turn even if the agent never read it."""
        overran = threading.Event()
        done, watcher = _bound_driven(self.name, self.kind, self.proc, self.root, budget, overran)
        try:
            code = self._exchange({**request, "deadline": f"{time.time() + budget - 60:.0f}"}, on_event)
        finally:
            done.set()
            watcher.join(timeout=30)
        if overran.is_set():
            return _timed_out(self.name, self.root, self.kind, budget, noted=request.get("type") != "warm")
        if self.proc is None and self.stopped_at is None and not self.taken and (self.says_taken or self.sent_at is None):
            return Warm.CLOSED
        return code

    def _current(self) -> bool:
        """The process can take this reply: it runs, from the approved code, the config.env and the access there are
        now."""
        return (self.alive() and self.code is not None and self.code == self.turn.before.get("code")
                and self.config == safe_read_bytes(self.root, "config.env", b"") and not self.access_changed())

    def _forget_status(self) -> None:
        """The status its process wrote while it replied. A run's status counts while its process lives, and this one
        lives on: the panel said "thinking" all through the pause. Another run's status is left alone."""
        if self.proc is None:                       # _clean_tmp removes a dead process's
            return
        with contextlib.suppress(OSError, ValueError, AttributeError, RecursionError):
            status = json.loads(safe_read(self.root, ".tmp/activity.json", "{}", errors="replace"))
            if status.get("pid") == self.proc.pid:
                unlink_beneath(self.root, ".tmp/activity.json")

    def access_changed(self) -> bool:
        """The operator changed what the instance may use since this process started. A process kept with a folder no
        longer shared, or a tool switched off, went on using it for as long as the conversation did."""
        broker = self.broker                        # the sweep asks while another thread may end the process
        return broker is not None and broker.access != _access(self.name)

    def _start(self) -> None:
        code = self.turn.before.get("code")
        config = safe_read_bytes(self.root, "config.env", b"")
        if self.model:
            self.model.pop("fallback", None)        # the last broker's: this one tries the plan again
        with settling(self.name):       # one launch at a time, with a sandbox profile of its own (as _run)
            _distinct_second(self.name)
            broker, cmd, env = _launch(self.name, self.root, self.kind, self.agent_args, None, code, shared=True,
                                       **({"model": self.model} if self.model else {}))
        broker.reply_in(self.talk_id)   # record_order: an order heard in this conversation names it as its source
        if not self.typed:
            broker.live_voice = True
        try:
            proc = _popen(cmd, self.root, env)
        except BaseException:
            try:
                broker.stop()
            finally:
                if env.get("SHAFT_CODE_ROOT"):
                    protected.remove(Path(env["SHAFT_CODE_ROOT"]))
            raise
        self.proc, self.broker, self.env, self.code, self.config = proc, broker, env, code, config
        talk = (code or {}).get("shaft/talk.py")
        self.says_taken = isinstance(talk, bytes) and WARM_TAKEN.encode() in talk
        self.turn.broker, self.turn.handoffs_seen, self.turn.config_seen = broker, 0, 0   # this reply's, from here
        self.events, self.err = queue.Queue(), []
        stem = self.talk_id + ("-typed" if self.typed else "")
        self.presence = Presence(self.name, stem, str(proc.pid), folder="warm").__enter__()
        self.started += 1
        threading.Thread(target=self._read, args=(proc, self.events), daemon=True).start()
        threading.Thread(target=self._drain, args=(proc, self.err), daemon=True).start()
        log(f"{self.name}: start {self.kind} {self.talk_id} warm, pid {proc.pid} {describe_knobs()}")

    def _read(self, proc, events: queue.Queue) -> None:
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                events.put(ev)
        events.put(None)
        proc.stdout.close()
        try:
            proc.wait(timeout=30)                   # reaped here: its pid is not alive for end_warm any more
        except subprocess.TimeoutExpired:
            pass
        if self.lock.acquire(blocking=False):       # quiet: nothing else will notice it ended
            try:
                if proc is self.proc:
                    self._end_process("it ended")
            finally:
                self.lock.release()

    @staticmethod
    def _drain(proc, keep: list[str]) -> None:
        """Its stderr, read as it comes (a pipe nobody reads stops its writer), the last ~4 KB kept."""
        for chunk in iter(lambda: proc.stderr.read(512), ""):
            keep.append(chunk)
            while sum(map(len, keep)) > 4096 and len(keep) > 1:
                keep.pop(0)
        proc.stderr.close()

    def _stop_taken(self) -> None:
        """Deliver the running request's Stop, once, if the agent can hear it (under _sig). A signal that comes while it
        still waits for the line is taken for one of the reply before and dropped: the stopped reply then ran on,
        and the next one waited WARM_STOP_GRACE_S for a new process (five times, 2026-12-24..28)."""
        proc = self.proc                            # read once: the reply may end its process meanwhile
        if self.stopped_at is None or self.signalled or proc is None or proc.poll() is not None:
            return
        if not self.taken and (self.says_taken or self.sent_at is None or time.monotonic() - self.sent_at <= WARM_TAKEN_S):
            return
        self.signalled = True
        try:
            os.killpg(proc.pid, signal.SIGINT)      # as a run of its own is stopped
        except OSError as e:
            log(f"{self.name}: warm {self.talk_id}: its Stop could not be delivered ({e})")

    def _send(self, line: str) -> bool:
        """Write the request's line; False when the process ended instead. A line longer than the pipe holds waits for
        the agent to read, so it goes in pieces: a Stop's time runs meanwhile, and an agent that never reads is ended."""
        proc, data = self.proc, memoryview(line.encode())
        fd = proc.stdin.fileno()
        os.set_blocking(fd, False)
        room = select.poll()
        room.register(fd, select.POLLOUT)
        while data:
            if self._overdue():
                return False
            if proc.poll() is not None:             # it ended in the pause, or before it had read it all
                self._ended()
                return False
            if room.poll(500):
                try:
                    data = data[os.write(fd, data):]
                except BlockingIOError:
                    continue
                except OSError:
                    self._ended()
                    return False
        self.sent_at = time.monotonic()
        return True

    def _overdue(self) -> bool:
        """A stopped reply has had its time: its process is ended."""
        if self.stopped_at is None or time.monotonic() - self.stopped_at <= WARM_STOP_GRACE_S:
            return False
        log(f"{self.name}: warm {self.talk_id} did not finish its stopped reply in {WARM_STOP_GRACE_S}s; "
            "its process is ended (the next reply starts a new one)")
        self._end_process("its stopped reply did not end")
        return True

    def _pump(self, on_event):
        while True:
            try:
                ev = self.events.get(timeout=0.5)
            except queue.Empty:
                ev = {}
            if ev is None:                          # EOF: the process ended
                return self._ended()
            if ev.get("type") == WARM_DONE:
                return None
            word = ev.get("type") == WARM_TAKEN
            with self._sig:                         # an older agent has no word for it: any event says it
                self.taken = self.taken or (ev.get("request") == self.requests if word else
                                            bool(ev) and (self.typed or not self.says_taken))
                self._stop_taken()
            # Looked at beside an event too: a reply that goes on writing never leaves the queue empty.
            if self._overdue():
                return self.proc_code
            if ev and not word:
                on_event(ev)

    def _ended(self) -> int | None:
        try:
            self.proc.wait(timeout=WARM_END_S)
        except subprocess.TimeoutExpired:
            pass
        self._end_process("it ended")
        return self.proc_code

    proc_code: int | None = None   # the exit code of the last process ended

    def _end_process(self, why: str) -> None:
        proc, broker, env, presence = self.proc, self.broker, self.env, self.presence
        if proc is None:
            return
        self.proc = self.broker = self.env = self.presence = None
        self.code = self.config = None
        try:
            try:
                proc.stdin.close()                  # EOF: answer_loop ends on its own
            except OSError:
                pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=WARM_END_S)
                except subprocess.TimeoutExpired:
                    pass
            _end_run(proc, self.root)               # its whole group, and whatever slipped out of it (B9)
            try:
                proc.wait(timeout=WARM_END_S)
            except subprocess.TimeoutExpired:
                pass
        finally:
            try:
                if broker is not None:
                    broker.stop()
            finally:
                if env and env.get("SHAFT_CODE_ROOT"):
                    protected.remove(Path(env["SHAFT_CODE_ROOT"]))
                if presence is not None:            # after the reap: a registered pid is never another process's
                    presence.__exit__(None, None, None)
        self.proc_code = proc.returncode
        log(f"{self.name}: end {self.kind} {self.talk_id} warm, pid {proc.pid} exit={proc.returncode} ({why}) "
            f"broker_calls={(broker.counts if broker is not None else None) or {}}")


def warm_pids(name: str) -> dict[str, int]:
    """{talk id (with -typed for typing): agent pid} of sessions the API still holds."""
    out = {}
    for talk_id, pid in _held(SUP_DIR / "warm" / name).items():
        try:
            out[talk_id] = int(pid)
        except ValueError:
            continue
    return out


def end_warm(name: str, wait_s: float = 20) -> list[int]:
    """End the instance's warm conversation agents (sessions the API keeps between replies), from any process.
    `shaft update` and `shaft delete` call it holding the run lock, so none of them is replying: a quiet process holds
    nothing and changes nothing, but it must not outlive an update (it would run the old code) or a delete (its folder
    goes). SIGTERM to each agent's group, then up to `wait_s` for it to be gone (its keeper reaps it and ends the rest
    of its session: broker, code copy, registration); SIGKILL after that. Returns the pids it signalled."""
    pids = []
    for talk_id, pid in warm_pids(name).items():
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            continue
        pids.append(pid)
        log(f"{name}: warm conversation {talk_id} (pid {pid}) ended from outside")
    deadline = time.monotonic() + wait_s
    while any(_pid_alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.1)
    for pid in pids:
        if _pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return pids

"""Scheduled jobs: an instance runs one of its own plugins every N minutes, without anyone installing
anything. wisp, 2026-10-16: "I can write the watcher … but the installation lives outside my sandbox".

A job is declared in the plugin's own manifest — `"schedule": {"every_minutes": 15, "args": {…}, "can_wake": true}`
in plugins/<name>/plugin.json — so the instance creates, changes or removes it by editing its plugin in a cycle (the
gate tests it, the commit records it). SHAFT's scheduler service runs due jobs as children (`shaft job run <name>
<plugin>`), each in the `run` sandbox with its own broker and egress proxy:
  - it writes only to .jobs/<plugin>/ (its state) and .tmp/ — a cycle running at the same time works on the code,
    notes and mind, and nothing of the job's is mistaken for its change;
  - no model (a job is a script: it never takes the local model, costs no tokens); no delegate_coding, trial or
    send_message (the instance it wakes does that);
  - at most MAX_CALLS supervisor tool calls, TIMEOUT_S seconds, MAX_OUTPUT characters delivered.
What it returns goes to the instance's inbox, from "job <plugin>"; nothing returned, nothing delivered. A run may
ask to wake the instance — `{"message": …, "wake": true}` — which starts a cycle as soon as it is idle, if the job
declared `can_wake`. Only jobs currently declared with `can_wake: false` are excluded from a timed wake; unknown jobs and
unreadable declarations count. Quiet output waits for another wake, including the idle rule. Explicit wakes have no rate limit (the operator,
2026-10-16). A job never overlaps itself: a run still going when the next comes due means that one is skipped and logged. Failures are visible: every run is logged in
.supervisor/jobs/<instance>.jsonl; after FAIL_REPORT failures in a row the instance gets one message with the last
error, and the job backs off (its interval doubles, up to a day) until it succeeds, its manifest changes, or the
instance marks its failure fixed. A repair is logged without recording a successful run.

What a job makes reaches the instance whole (2026-10-31: Tundra's
morning brief could not write notes/ and its 20 KB fallback was cut at 4,000 characters, the rest nowhere it was told):
  - hand-off: `{"message": …, "files": ["brief.md", …]}` — at most MAX_FILES files of MAX_FILE_BYTES from its state
    folder — are copied beside the inbox message (inbox/<stamp>-from-job-<plugin>.files/), which lists them with their
    sizes, and names each refused one with why; a text past MAX_OUTPUT is kept there whole and the cut names the file;
  - publish: `"publishes": {"notes/briefing.md": "briefing.md"}` in the schedule — targets under notes/ only, sources
    in its state folder — copies each source that changed since it was last published onto its target, atomically,
    after a successful run only (the instance's next notes commit records it);
  - the broker's `run` inside a job writes only the job's own set when SHAFT_JOB_RUN_CONFINED is 1 (until then a
    plugin reached notes/ through it, and the job's write limit protected nothing);
  - `"long": true`: LONG_TIMEOUT_S and LONG_CALLS instead of TIMEOUT_S and MAX_CALLS, one long job at a time per
    instance, SHAFT_JOB_CHECKPOINT in its environment; a run that times out having written that checkpoint since it
    started is resumed at the next scheduler tick with SHAFT_JOB_RESUME=1, up to LONG_RESUMES times, then gives up
    (one message to the instance).
"""
from __future__ import annotations

import calendar
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import resource
import signal
import stat
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .core import (jsonl_lines, HOME, INSTANCES, PYTHON, SUP_DIR, TooBig, UnsafePath, _tool_settings, _update_tool_settings,
                   dir_beneath, instance_root, knob, list_beneath, positive_int, log, safe_mkdir, safe_read,
                   safe_read_bytes, safe_write, whole)


def _switch(s: str) -> bool:
    if s not in ("0", "1"):
        raise ValueError(f"must be 0 or 1, not {s!r}")
    return s == "1"



MIN_MINUTES, _ = knob(
    "SHAFT_JOB_MIN_MINUTES", "5", positive_int, "the shortest interval an instance's own job (a plugin on a timer) may "
    "run at", group="Inbox and benchmarks", services=("runs", "api", "scheduler"))
MAX_MINUTES = 7 * 24 * 60
MAX_JOBS, _ = knob(
    "SHAFT_JOBS_MAX", "12", positive_int, "scheduled plugins (jobs) an instance may run; beyond it, the rest by name "
    "are not run", group="Inbox and benchmarks", services=("runs", "api", "scheduler"))
TIMEOUT_S = 120
MAX_CALLS = 30
MAX_OUTPUT = 4000
MAX_KEPT = 1024 ** 2          # characters of a cut output kept whole beside its message
MAX_FILES = 5                 # files one run hands over, and targets one schedule publishes
MAX_FILE_BYTES = 256 * 1024   # each of them
LONG_TIMEOUT_S, _ = knob(
    "SHAFT_JOB_LONG_TIMEOUT_S", "900", positive_int, "seconds one run of a long scheduled job (\"long\": true in its "
    "schedule) may take before it is stopped (and resumed if it wrote its checkpoint)", group="Inbox and benchmarks",
    services=("runs", "api", "scheduler"))
LONG_CALLS, _ = knob(
    "SHAFT_JOB_LONG_CALLS", "200", positive_int, "supervisor tool calls one run of a long scheduled job may make",
    group="Inbox and benchmarks", services=("runs", "api", "scheduler"))
LONG_RESUMES, _ = knob(
    "SHAFT_JOB_LONG_RESUMES", "4", whole, "times a long scheduled job that timed out after writing its checkpoint is "
    "resumed before it gives up (0: never resumed)", group="Inbox and benchmarks",
    services=("runs", "api", "scheduler"))
RUN_CONFINED, _ = knob(
    "SHAFT_JOB_RUN_CONFINED", "0", _switch, "1: the broker's `run` inside a scheduled job writes only where the job "
    "may (.jobs/<plugin>/, .tmp/, .browser/); 0: where a cycle's `run` may (notes/, code). Turn it on once every "
    "instance's scheduled plugins publish through `publishes`", group="Inbox and benchmarks",
    services=("runs", "api", "scheduler"))
FAIL_REPORT = 3
INTERMITTENT_WINDOW = 10
INTERMITTENT_REPORT = 3
INTERMITTENT_COOLDOWN = 24 * 60 * 60
BACKOFF_CAP = timedelta(days=1)
OFF_IN_JOBS = {**dict.fromkeys(("archive_save", "archive_label", "archive_link"), "in a scheduled job (your next cycle can change it)"),
               "link_to_group": "in a scheduled job (link work in a conversation or cycle)",
               "propose_to_group": "in a scheduled job (propose context in a conversation or cycle)",
               "delegate_coding": "in a scheduled job (it is a script; your next cycle can delegate)",
               "doc_suggestion": "in a scheduled job (your next cycle can decide it)",
               "job_fixed": "in a scheduled job (mark a repair in a cycle or conversation)",
               "work_done": "in a scheduled job (close work in a cycle or conversation)",
               "withdraw_held": "in a scheduled job (a held change is decided by the cycle)",
               "trial": "in a scheduled job (your next cycle can propose one)",
               "ask_marks": "in a scheduled job (the cycle it wakes can ask the operator)",
               "ask_photo": "in a scheduled job (the cycle it wakes can ask the operator)",
               "send_message": "in a scheduled job: what it returns reaches your inbox; the cycle it wakes can "
                               "write to the operator",
               "secret_set": "in a scheduled job (keys are managed in a cycle)",
               "secret_login": "in a scheduled job (keys are managed in a cycle)",
               "account_new": "in a scheduled job (accounts are created in a conversation reply)",
               "secret_delete": "in a scheduled job (keys are managed in a cycle)",
               "set_config": "in a scheduled job (your config is changed in a cycle)",
               "nothing_to_do": "in a scheduled job (a job is not a cycle)",
               "urgent_alert": "in a scheduled job (only at the operator's request in chat)",
               "wait_for": "in a scheduled job (put work down in a cycle or conversation)",
               "wait_close": "in a scheduled job (close a wait in a cycle or conversation)",
               "drop_order": "in a scheduled job (only at the operator's request in chat)",
               "record_order": "in a scheduled job (an order is recorded by the cycle or conversation that heard it)"}


def _dir() -> Path:
    return SUP_DIR / "jobs"   # read at call time: tests move SUP_DIR


def _state_path() -> Path:
    return _dir() / "state.json"


def _load_state() -> dict:
    try:
        st = json.loads(_state_path().read_text())
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    tmp = _state_path().with_name(f"state.{os.getpid()}.tmp")   # one per process: a shared name was renamed away
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(_state_path())


@contextlib.contextmanager
def _editing_lock():
    """The state file's lock, for anyone rewriting it (here, and `shaft delete`: supervisor/delete.py)."""
    _dir().mkdir(parents=True, exist_ok=True)
    with open(_dir() / "state.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def _editing_state():
    """Load, change and save the state under one lock. Every job run is its own process, and the scheduler and the
    jobs write the same file: until 2026-10-19 two jobs ending in the same second shared one temp name (the second
    rename failed: FileNotFoundError, the job counted as failed) and could overwrite each other's update."""
    with _editing_lock():
        st = _load_state()
        yield st
        _save_state(st)


def _update(name: str, plugin: str, **changes) -> dict:
    with _editing_state() as st:
        entry = st.setdefault("jobs", {}).setdefault(name, {}).setdefault(plugin, {})
        entry.update(changes)
    return entry


def entry(name: str, plugin: str) -> dict:
    return dict(_load_state().get("jobs", {}).get(name, {}).get(plugin, {}))


# -- the operator's switch -------------------------------------------------------------------------------------------
def jobs_off(name: str) -> bool:
    """`shaft jobs <name> off`: kept in the supervisor's folder, so the instance cannot switch them back on."""
    return bool(_tool_settings(name).get("jobs_off"))


def set_jobs_off(name: str, off: bool) -> None:
    _update_tool_settings(name, jobs_off=True if off else None)


# -- what the instance declared ----------------------------------------------------------------------------------------
def uncommitted(root: Path) -> set[str] | None:
    """Plugin folders whose files differ from the instance's last commit — being written by a cycle or a
    conversation, or just reverted by the gate. None if git cannot tell (then no job runs: fail closed).
    A job runs only committed, gate-tested code (2026-10-16: wisp's watcher ran mid-conversation, half-written —
    "NameError: name 'broker' is not defined" — and a plugin.json written before its main.py was reported as broken)."""
    from .core import git_wt
    try:
        r = git_wt(root, "status", "--porcelain", "--untracked-files=all", "--", "plugins", check=False,
                   project=Path(root).parent.parent)
    except SystemExit as e:   # not a registered worktree
        log(f"jobs: {root.name}: cannot tell which plugins are committed ({e}); no job runs")
        return None
    if r.returncode != 0:
        log(f"jobs: {root.name}: git status failed ({r.stderr.strip()[:200]}); no job runs")
        return None
    out = set()
    for line in r.stdout.splitlines():
        path = line[3:].strip().strip('"').split(" -> ")[-1]
        parts = Path(path).parts
        if len(parts) >= 2 and parts[0] == "plugins":
            out.add(parts[1])
    return out


def declared(name: str, root: Path | None = None, committed: bool = False) -> tuple[list[dict], list[str]]:
    """(jobs, problems): every committed plugin whose manifest has a valid `schedule` (at most MAX_JOBS, by name),
    and why each other committed schedule is not run. A plugin with uncommitted changes is neither: it waits.
    `committed`: `root` is a commit's tree (a trial replay's copy, no git of its own), so every plugin in it is."""
    from . import docs
    root = Path(root or instance_root(name))
    jobs, problems = [], []
    changing = set() if committed else uncommitted(root)
    if changing is None:
        return [], []
    for plugin in list_beneath(root, "plugins"):   # read without following a link (core.safe_read)
        if plugin in changing:
            continue
        try:
            text = safe_read(root, f"plugins/{plugin}/plugin.json", errors="replace")
        except (OSError, UnsafePath):
            continue
        try:
            spec = json.loads(text)
        except ValueError as e:
            if '"schedule"' in text:
                problems.append(f"plugins/{plugin}/plugin.json does not parse ({e}), so its schedule is not run")
            continue
        sched = spec.get("schedule") if isinstance(spec, dict) else None
        if sched is None:
            continue
        why = _invalid(sched)
        if why:
            problems.append(f"plugins/{plugin}: schedule not run — {why}")
            continue
        if not (root / "plugins" / plugin / "main.py").is_file():
            problems.append(f"plugins/{plugin}: schedule not run — no main.py")
            continue
        jobs.append({"plugin": plugin, "every_minutes": int(sched["every_minutes"]), "args": sched.get("args") or {},
                     "can_wake": bool(sched.get("can_wake", False)), "long": bool(sched.get("long", False)),
                     "publishes": {docs.nfc(t): source for t, source in (sched.get("publishes") or {}).items()},
                     "hash": hashlib.sha256(json.dumps(sched, sort_keys=True).encode()).hexdigest()[:16]})
    if len(jobs) > MAX_JOBS:
        problems.append(f"{len(jobs)} scheduled plugins; at most {MAX_JOBS} run — not run: "
                        + ", ".join(j["plugin"] for j in jobs[MAX_JOBS:]))
        jobs = jobs[:MAX_JOBS]
    return jobs, problems


def _manifest_text(name: str, plugin: str) -> str:
    return safe_read(instance_root(name), f"plugins/{plugin}/plugin.json", "", errors="replace")


KEYS = ("every_minutes", "args", "can_wake", "publishes", "long")


def _plain(rel) -> bool:
    """A relative path with plain components: no absolute path, no `..`, `.` or empty part."""
    return isinstance(rel, str) and bool(rel) and not rel.startswith("/") and "\\" not in rel and "\0" not in rel \
        and all(p not in ("", ".", "..") for p in rel.split("/"))


def _invalid(sched) -> str:
    if not isinstance(sched, dict):
        return "`schedule` must be an object: {\"every_minutes\": 15, \"args\": {...}, \"can_wake\": false}"
    extra = set(sched) - set(KEYS)
    if extra:
        return f"unknown key(s) {sorted(extra)} ({', '.join(KEYS)})"
    m = sched.get("every_minutes")
    if not isinstance(m, int) or isinstance(m, bool):
        return "every_minutes must be a whole number of minutes"
    if not MIN_MINUTES <= m <= MAX_MINUTES:
        return f"every_minutes {m} is outside {MIN_MINUTES}–{MAX_MINUTES} (SHAFT_JOB_MIN_MINUTES)"
    if not isinstance(sched.get("args", {}), dict):
        return "args must be an object (the arguments run() gets)"
    if not isinstance(sched.get("can_wake", False), bool):
        return "can_wake must be true or false"
    if not isinstance(sched.get("long", False), bool):
        return "long must be true or false"
    pub = sched.get("publishes", {})
    if not isinstance(pub, dict):
        return ("publishes must be an object: {\"notes/briefing.md\": \"briefing.md\"} (target under notes/: source "
                "in the job's state folder .jobs/<plugin>/)")
    if len(pub) > MAX_FILES:
        return f"publishes names {len(pub)} targets; at most {MAX_FILES}"
    for target, source in pub.items():
        if not _plain(target) or target.split("/")[0] != "notes" or target.count("/") < 1:
            return (f"publishes target {target!r} is not under notes/: a job publishes only to notes/ (never code, "
                    "plugins, skills, tests, shaft, self or memory)")
        if not _plain(source):
            return (f"publishes {target!r}: its source must be a path inside the job's state folder (.jobs/<plugin>/), "
                    f"e.g. \"briefing.md\", not {source!r}")
    return ""


def report_problems(name: str, problems: list[str]) -> None:
    """Each distinct problem reaches the instance's inbox once (the scheduler checks every tick)."""
    if not problems:
        return
    key = hashlib.sha256("\n".join(problems).encode()).hexdigest()[:16]
    with _editing_state() as st:
        if st.setdefault("reported", {}).get(name) == key:
            return
        st["reported"][name] = key
    _deliver(name, "scheduler", "Some of my scheduled jobs are not run:\n\n" + "\n".join(f"- {p}" for p in problems))
    log(f"{name}: jobs not run — " + "; ".join(problems))


# -- when ---------------------------------------------------------------------------------------------------------------
def interval(job: dict, e: dict) -> timedelta:
    """Its own interval, doubled per failure past the FAIL_REPORT-th (up to a day), until a run succeeds or the
    manifest changes or the failure is marked fixed."""
    base = timedelta(minutes=job["every_minutes"])
    fails = e.get("fails", 0) if e.get("hash") == job["hash"] else 0
    return min(base * (2 ** max(0, fails - FAIL_REPORT + 1)), max(base, BACKOFF_CAP))


def due(name: str, job: dict, now: datetime) -> bool:
    e = entry(name, job["plugin"])
    last = e.get("last_start")
    if job.get("long") and e.get("resume") and e.get("hash") == job["hash"]:
        from .runner import REFUSAL_RETRY
        return e.get("status") != "refused" or not last or now - datetime.fromisoformat(last) >= REFUSAL_RETRY
    return not last or now - datetime.fromisoformat(last) >= interval(job, e)


def _job_to_fix(declared_jobs: list[dict], plugin: str) -> dict:
    job = next((j for j in declared_jobs if j["plugin"] == plugin), None)
    if job is None:
        names = ", ".join(j["plugin"] for j in declared_jobs) or "(none)"
        raise ValueError(f"unknown scheduled job {plugin!r}; declared jobs: {names}")
    return job


def _fix_entry(job: dict, e: dict, how: str, now: datetime, running: bool = False) -> dict:
    how = " ".join(how.split())
    if not how:
        raise ValueError("how must say what was fixed and how you checked it")
    if running or _running(e):
        raise ValueError("job is running now; wait for its outcome")
    fails = e.get("fails", 0)
    if e.get("hash") != job["hash"] or type(fails) is not int or fails <= 0:
        raise ValueError("job is not failing under its current schedule")
    e.update(fails=0, last_error=None, status="fixed")
    return {"ts": now.isoformat(timespec="seconds"), "plugin": job["plugin"], "hash": job["hash"],
            "fixed": how[:299] + "…" if len(how) > 300 else how}


def mark_fixed(name: str, plugin: str, how: str) -> str:
    """Clear a checked repair from the current failure state, preserving the last actual run."""
    declared_jobs, _ = declared(name, committed=True)  # a repair may have edited the plugin in this cycle
    with _editing_state() as st:
        job = _job_to_fix(declared_jobs, plugin)
        e = st.get("jobs", {}).get(name, {}).get(plugin, {})
        row = _fix_entry(job, e, how, datetime.now())
        _log_row(name, row)
    return f"Marked {plugin} fixed. Its next run decides whether it is failing again."


# -- one run ------------------------------------------------------------------------------------------------------------
def _slot_file(*what: str) -> Path:
    """Of an instance, or of a job of it. A folder each: joined in one name, `a-b` with `c` is `a` with `b-c`."""
    return _dir().joinpath("slots", *what[:-1], f"{what[-1]}.lock")


@contextlib.contextmanager
def _slot(*what: str):
    """One run at a time of a job, and of the long ones one per instance (the scheduler starts no second one; this holds
    for `shaft job run` too): yields its open file, None if another holds it. A process that got the file holds it too, until
    this one gives it up."""
    path = _slot_file(*what)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        try:
            yield lock
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _boot() -> str:
    """Stands for this start of the Mac, since process numbers begin again with the next; "" when it cannot be told."""
    try:
        return subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@contextlib.contextmanager
def _usual_stop():
    """What SIGTERM does is put back after a run, which has its own way (_run)."""
    usual = signal.getsignal(signal.SIGTERM)
    try:
        yield
    finally:
        if signal.getsignal(signal.SIGTERM) is not usual:
            signal.signal(signal.SIGTERM, usual)


def _end_left_over(name: str, plugin: str) -> None:
    """End what is at work of a run whose supervisor was killed: it goes on by itself, writes where the next one does, and
    nothing else would stop it. Its first process wrote its number with the job's slot before it began, and the number went
    when the run ended. What that process started may be at work without it, and without the slot."""
    path = _slot_file("run", name, plugin)
    try:
        pid, boot = path.read_text().split()
        pid, wrote = int(pid), path.stat().st_mtime
        if boot != _boot():
            return
        said = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5,
                              env={"LC_ALL": "C", "TZ": "UTC"}).stdout.strip()
        # It wrote as it began, whatever it runs now: one that began at another time is another's. With none, its number
        # was not given again for as long as anything of its group is there
        if said and abs(calendar.timegm(time.strptime(said, "%a %b %d %H:%M:%S %Y")) - wrote) > 5:
            return
        if _running(entry(name, plugin)):                        # asked last: whoever wrote its number said so before
            return
        os.killpg(pid, signal.SIGKILL)
        log(f"{name}: job {plugin}: what a stopped run had left at work was ended")
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    for _ in range(50):
        with _slot("run", name, plugin) as free:
            if free:
                return
        time.sleep(0.1)


def run(name: str, plugin: str) -> int:
    """One run of a job: the plugin in the job sandbox, its output to the inbox, a wake request kept for the
    scheduler. Returns 0 on success, 1 on a failed run, 2 if there is no such job, 3 if it is running already, or is a long
    job and another of the instance is running, or runner.REFUSED if its sandbox cannot be built."""
    root = instance_root(name)
    job = next((j for j in declared(name, root)[0] if j["plugin"] == plugin), None)
    if job is None:
        changing = plugin in (uncommitted(root) or set())
        log(f"{name}: job {plugin} not run — " + ("it is being changed (not committed yet)" if changing
                                                  else "it is not (or no longer) a valid scheduled plugin"))
        return 2

    def skipped(why: str, said: str) -> int:
        _log_row(name, {"ts": datetime.now().isoformat(timespec="seconds"), "plugin": plugin, "skipped": why})
        log(f"{name}: job {plugin} not run — {said} (one at a time)")
        return 3
    _end_left_over(name, plugin)
    with _usual_stop(), _slot("run", name, plugin) as mine:      # two would write one file, and nobody could tell whose it is
        if not mine:
            return skipped("it is running already", "it is running already")
        if not job["long"]:
            return _run(name, root, job, mine)
        with _slot("long", name) as free:
            return _run(name, root, job, mine) if free else skipped("another long job of mine is running",
                                                              f"another long job of {name} is running")


def _run(name: str, root: Path, job: dict, slot) -> int:
    from . import core, pyenv, sandbox
    from .broker import Broker
    from .core import secrets_env
    plugin, long = job["plugin"], job["long"]
    timeout, max_calls = (LONG_TIMEOUT_S, LONG_CALLS) if long else (TIMEOUT_S, MAX_CALLS)
    before = entry(name, plugin)
    resumed = int(before.get("resume") or 0) if long and before.get("hash") == job["hash"] else 0
    # What the last run left half done may be gone on with. One that was marked fixed since was no less unfinished
    unfinished = before.get("unfinished", before.get("status") not in (None, "done"))
    started, stamp = time.monotonic(), datetime.now()
    # resume cleared while it runs: the tick would otherwise find it due every 30 s and log it as skipped
    _update(name, plugin, last_start=stamp.isoformat(timespec="seconds"), running=stamp.isoformat(timespec="seconds"),
            pid=os.getpid(), resume=None, unfinished=True)
    # The project the instance lives in (its broker's own folder, grants and environment are found from it).
    broker = Broker(name, root.parent.parent, secrets_env(), SUP_DIR / "broker.log", max_calls=max_calls)
    broker.unavailable = dict(OFF_IN_JOBS)
    broker.model_allowed = False
    from .runner import RunRefused, _refused, check_settings
    prof = None
    try:
        check_settings(broker)
        state_dir = safe_mkdir(root, f".jobs/{plugin}")
        broker.run_confined_to = state_dir if RUN_CONFINED else None
        safe_mkdir(root, ".tmp")
        home = safe_mkdir(root, f".jobs/{plugin}/.home")
        prof = state_dir / ".job.sb"
        broker.start()
        prof.write_text(sandbox.job_profile(root, HOME, state_dir, broker.shared, egress_port=broker.egress.port,
                                            broker_port=broker.port, env_root=broker.env_root,
                                            shared_write=broker.shared_write))
        try:
            env_dirs = pyenv.path_dirs(root, broker.env_root)
        except core.RuntimeLayoutError as e:          # the app's runtime laid out wrong: the job is refused, saying so
            raise RunRefused(str(e)) from None
    except RunRefused as e:
        if prof is not None:
            broker.stop()
            prof.unlink(missing_ok=True)
        _update(name, plugin, resume=before.get("resume"), unfinished=unfinished, status="refused", last_error=str(e))
        _log_row(name, {"ts": stamp.isoformat(timespec="seconds"), "plugin": plugin, "hash": job["hash"],
                        "done": datetime.now().isoformat(timespec="seconds"), "refused": str(e)})
        _update(name, plugin, running=None, pid=None)
        log(f"{name}: job {plugin} refused — {e}")
        return _refused(name, e)
    python = pyenv.python(broker.env_root)
    env = {"PATH": ":".join([*env_dirs, str(Path(PYTHON).parent), "/usr/bin:/bin"]),
           "HOME": str(home), "TMPDIR": str(home), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
           "SHAFT_ROOT": str(root), "SHAFT_BROKER_URL": f"http://127.0.0.1:{broker.port}",
           "SHAFT_BROKER_TOKEN": broker.token, "SHAFT_JOB": plugin, "SHAFT_JOB_STATE": f".jobs/{plugin}",
           **broker.sandbox_env(), **pyenv.uv_env(root)}
    if long:
        env.update(SHAFT_JOB_CHECKPOINT=f".jobs/{plugin}/{CHECKPOINT}", SHAFT_JOB_RESUME="1" if resumed else "0")
    for key, value in (*broker.shared_vars().items(),
                       ("SHAFT_GDRIVE", broker.gdrive_env()), ("SHAFT_GCHAT", broker.gchat_env()),
                       ("SHAFT_MESSENGER", broker.messenger_env()),
                       ("SHAFT_MAIL", broker.mail_env()), ("SHAFT_CALENDAR", broker.calendar_env())):
        if value:
            env[key] = value

    boot, hold, asked = _boot(), True, False

    def limits():
        resource.setrlimit(resource.RLIMIT_CPU, (timeout + 5, timeout + 5))
        resource.setrlimit(resource.RLIMIT_FSIZE, (100 * 1024 ** 2, 100 * 1024 ** 2))
        os.ftruncate(slot.fileno(), 0)                           # who holds the slot, should this process be killed
        os.write(slot.fileno(), f"{os.getpid()} {boot}".encode())

    def stopped(*_):                                             # no SystemExit: what goes on past errors would go on
        nonlocal asked
        asked = True
        if not hold:                                             # while it starts, its number is not known here yet
            raise KeyboardInterrupt
    timed_out, since_ns, proc = False, time.time_ns(), None
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stopped)
    try:
        begun = _publishing(name, root, job, bool(resumed) or unfinished)
        proc = subprocess.Popen(sandbox.wrap(prof, [python, "-E", "-s", "-m", "shaft.plugin_runner", plugin]),
                                cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True, preexec_fn=limits,
                                pass_fds=(slot.fileno(),))       # the job's slot is taken for as long as it lives
        hold = False
        if asked:
            raise KeyboardInterrupt
        try:
            out, err = proc.communicate(json.dumps(job["args"]), timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):                   # refused when nothing but its own ended process is there
                os.killpg(proc.pid, signal.SIGKILL)
            try:
                out, err = proc.communicate(timeout=LAST_WORDS_S)
            except subprocess.TimeoutExpired as e:               # one it started in a session of its own holds its output
                out, err = ((part or b"").decode(errors="replace") for part in (e.stdout, e.stderr))
                proc.stdout.close()
                proc.stderr.close()
            # It may have ended by itself, and only what it left behind held its output: what it gave stays
            timed_out = proc.wait() == -signal.SIGKILL
        hold = True                                              # it is over: what it gave is not lost for a stop
        code = proc.returncode
    except BaseException:
        _update(name, plugin, running=None, pid=None)
        raise
    finally:
        hold = True
        if proc is not None:                                     # also what it started and left behind: it writes there too
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            os.ftruncate(slot.fileno(), 0)                       # nothing of it is at work
        broker.stop()
        prof.unlink(missing_ok=True)
    seconds = round(time.monotonic() - started, 1)
    ok = code == 0 and not timed_out
    # done and hash: when its outcome became known, and under which schedule — what a trial replay needs to show the
    # record exactly as it stood at a moment (describe(as_of=…)); ts stays the start, as shown
    row = {"ts": stamp.isoformat(timespec="seconds"), "plugin": plugin, "seconds": seconds,
           "exit": None if timed_out else code, "timed_out": timed_out, "calls": broker.calls, "hash": job["hash"]}
    if long:
        row["resumed"] = resumed
    check_intermittent = False
    if ok:
        message, wake, note, files = _outcome(out, job)
        published = _publish(name, root, job, begun)
        outcome = _deliver_job(name, plugin, message, note, files)
        duplicate = outcome == "duplicate"
        delivered = outcome is True
        if duplicate:
            wake = False
        row.update(out_chars=len(out), delivered=delivered, wake=wake,
                   **({"duplicate": True} if duplicate else {}))
        if published:
            row["published"] = published
        if wake:
            request_wake(name, plugin)
        _update(name, plugin, fails=0, hash=job["hash"], last_ok=row["ts"], last_error=None, status="done", unfinished=False)
    elif long and timed_out and resumed < LONG_RESUMES and _checkpointed(root, plugin, since_ns):
        # not a failure: it saved its place, and goes on at the next tick
        row.update(error=f"stopped after {timeout} s; resumed from its checkpoint at the next tick", resuming=True)
        _update(name, plugin, hash=job["hash"], resume=resumed + 1, status=f"resuming {resumed + 1} of {LONG_RESUMES}")
    else:
        error = f"killed after {timeout} s" if timed_out else f"exit {code}: {(err or '').strip()[-1200:]}"
        e = entry(name, plugin)
        fails = (e.get("fails", 0) if e.get("hash") == job["hash"] else 0) + 1
        gave_up = long and timed_out and (resumed > 0 or _checkpointed(root, plugin, since_ns))
        row.update(error=error[:1500], **({"gave_up": True} if gave_up else {}))
        _update(name, plugin, fails=fails, hash=job["hash"], last_error=error[:1500],
                status="gave up" if gave_up else "failed")
        if gave_up:
            _deliver(name, "scheduler", f"My long job {plugin} gave up: it was stopped after {timeout} s "
                                        f"{resumed + 1} time(s) in a row ({resumed} resume(s) from its checkpoint; at "
                                        f"most {LONG_RESUMES}). Its checkpoint stays in .jobs/{plugin}/{CHECKPOINT}; "
                                        "it starts afresh at its next interval.")
        if fails == FAIL_REPORT:
            nxt = interval(job, {"fails": fails, "hash": job["hash"]})
            _deliver(name, "scheduler", f"My scheduled job {plugin} failed {fails} times in a row; it now runs every "
                                        f"{int(nxt.total_seconds() // 60)} minutes until it succeeds or I change "
                                        f"its schedule or mark it fixed. Last error:\n\n```\n{error[-1500:]}\n```")
        elif fails < FAIL_REPORT:   # from 3 in a row on, the in-a-row message (and its backoff) speaks for it
            check_intermittent = True
    row["done"] = datetime.now().isoformat(timespec="seconds")   # its delivery and state are written: now it is known
    _log_row(name, row)
    # Keep the running marker through the outcome log so a concurrent mark_fixed cannot precede this run.
    _update(name, plugin, running=None, pid=None)
    if check_intermittent:
        _report_intermittent(name, row, timeout)
    log(f"{name}: job {plugin} {'ok' if ok else 'resuming' if row.get('resuming') else 'FAILED'} in {seconds}s"
        + (f" (resume {resumed})" if resumed else "")
        + (f", delivered {row.get('out_chars', 0)} chars" if row.get("delivered") else
           ", same message as last time, not delivered" if row.get("duplicate") else "")
        + (f", published {', '.join(row['published'])}" if row.get("published") else "")
        + (", asked to wake me" if row.get("wake") else "") + ("" if ok else f" — {row['error'][:200]}"))
    return 0 if ok else 1


CHECKPOINT = "checkpoint.json"
LAST_WORDS_S = 5                   # for what a stopped job had written


def _checkpointed(root: Path, plugin: str, since_ns: int) -> bool:
    """Whether the long job wrote its checkpoint (a plain file, not a link) since its run started."""
    try:
        fd = dir_beneath(root, (".jobs", plugin))
    except (OSError, UnsafePath):
        return False
    try:
        st = os.stat(CHECKPOINT, dir_fd=fd, follow_symlinks=False)
    except OSError:
        return False
    finally:
        os.close(fd)
    return stat.S_ISREG(st.st_mode) and st.st_mtime_ns >= since_ns


def _outcome(out: str, job: dict) -> tuple[str, bool, str, object]:
    """(message, wake, note, files) from what run() returned: a plain string, or {"message": …, "wake": …,
    "files": […]}. The message is whole: delivery cuts it (_deliver_job), keeping all of it beside the message."""
    text, wake, note, files = out.strip(), False, "", None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict) and ("message" in data or "wake" in data or "files" in data):
            text = str(data.get("message") or "").strip()
            files = data.get("files")
            asked = data.get("wake") is True
            if asked and not job["can_wake"]:
                note = ("\n\n[This job asked to wake me, but its schedule does not say can_wake: true — so it did not; "
                        "this message waited for my next wake.]")
            wake = asked and job["can_wake"]
    return text, wake, note, files


def _handoff(root: Path, plugin: str, files) -> tuple[list[tuple[str, bytes]], list[str]]:
    """The files a run hands over, read from its own state folder without following a link, and why each refused one
    is: ([(name, bytes)], ["path: why"])."""
    if files is None or files == []:
        return [], []
    if not isinstance(files, list):
        return [], [f"`files` must be a list of paths in .jobs/{plugin}/, not {type(files).__name__}"]
    loaded, refused = [], []
    for i, f in enumerate(files):
        shown = str(f)[:200]
        if i >= 4 * MAX_FILES:   # a runaway list is not read to its end
            refused.append(f"and {len(files) - i} more paths, not read")
            break
        if len(loaded) >= MAX_FILES:
            refused.append(f"{shown}: more than {MAX_FILES} files in one run")
            continue
        rel = f.removeprefix(f".jobs/{plugin}/") if isinstance(f, str) else f
        if not _plain(rel):
            refused.append(f"{shown}: not a path inside my job's own folder .jobs/{plugin}/")
            continue
        try:
            data = safe_read_bytes(root, f".jobs/{plugin}/{rel}", limit=MAX_FILE_BYTES)
        except TooBig:
            refused.append(f"{shown}: over {MAX_FILE_BYTES // 1024} KB")
            continue
        except UnsafePath:
            refused.append(f"{shown}: a link, or not a plain file (links are not followed)")
            continue
        except OSError as e:
            refused.append(f"{shown}: {e.strerror or e}")
            continue
        loaded.append((Path(rel).name, data))
    return loaded, refused


def _deliver_job(name: str, plugin: str, text: str, note: str, files) -> bool | str:
    """A run's message to the inbox, with the files it handed over beside it (inbox/<stem>.files/) and, past
    MAX_OUTPUT, its whole text there too, named by the cut. Nothing to say and no file: nothing delivered."""
    from . import messages
    root = instance_root(name)
    loaded, refused = _handoff(root, plugin, files)
    if not text and not loaded and not refused:
        return False
    refused_note = ("\n\nFiles this job named that were not delivered:\n" + "\n".join(f"- {r}" for r in refused)
                    if refused else "")
    h = hashlib.sha256((text[:MAX_KEPT] + note + refused_note).encode("utf-8", errors="replace"))
    for fname, data in loaded:
        h.update(b"\0" + fname.encode("utf-8", errors="replace") + b"\0" + len(data).to_bytes(8, "big") + data)
    digest = h.hexdigest()
    before = entry(name, plugin)
    if before.get("last_message") == digest:   # its hand-off stays: no new delivery, so still the only copy
        _update(name, plugin, duplicates=int(before.get("duplicates") or 0) + 1)
        return "duplicate"
    _prune_files(root, plugin)
    stamp = datetime.now()
    stem = _stem(stamp, f"job {plugin}")
    whole = len(text) > MAX_OUTPUT
    atts = messages.store_attachments(root, f"inbox/{stem}.files",
                                      ([("output.txt", text[:MAX_KEPT].encode())] if whole else []) + loaded)
    body = text
    if whole:
        kept = atts[0]["rel"]
        body = (text[:MAX_OUTPUT] + f"\n[… cut at {MAX_OUTPUT} of {len(text)} characters; the whole text: {kept}"
                + (f" (its first {MAX_KEPT})" if len(text) > MAX_KEPT else "") + "]")
    body += note
    handed = atts[1:] if whole else atts
    if handed:
        body += ("\n\nFiles this job handed me, whole (read them with offsets; they are removed once this message is "
                 "archived and the job delivers again — copy what I keep into notes/):\n"
                 + "\n".join(f"- {a['rel']} ({messages.size_text(a['bytes'])})" for a in handed))
    body += refused_note
    _deliver(name, f"job {plugin}", body, stamp=stamp, attachments=atts)
    _update(name, plugin, last_message=digest)
    return True


def _prune_files(root: Path, plugin: str) -> None:
    """The file folders of this job's earlier messages that have left the inbox (archived once read): removed, so
    hand-offs do not pile up in the instance's inbox (and its mind store). Through descriptors: a link is removed
    itself, never followed."""
    import shutil
    suffix = f"-from-job-{plugin.replace(' ', '-')}.files"
    names = list_beneath(root, "inbox")
    try:
        fd = dir_beneath(root, ("inbox",))
    except (OSError, UnsafePath):
        return
    try:
        for n in names:
            if n.endswith(suffix) and n.removesuffix(".files") + ".md" not in names:
                try:
                    st = os.stat(n, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        shutil.rmtree(n, dir_fd=fd)
                    else:
                        os.unlink(n, dir_fd=fd)
                except OSError as e:
                    log(f"{root.name}: job {plugin}: could not remove inbox/{n}: {e}")
    finally:
        os.close(fd)


def _leads(step, name: str, target: str, *args) -> str:
    """A step of doc_lead for the document that a job publishes as `target`. What goes wrong there never costs the run: a
    text whose start is not known waits."""
    if rel := _document(target):
        try:
            return step(name, rel, *args) or ""
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            with contextlib.suppress(OSError):
                log(f"{name}: when a job began is not noted for {target}: {type(e).__name__}: {e}")
    return ""


def _publishing(name: str, root: Path, job: dict, resumed: bool) -> dict[str, str]:
    """{target: what stands for this run, which is about to start} (doc_lead.job_begins)."""
    from . import doc_lead
    begun = {}
    for target, source in (job["publishes"] or {}).items():
        try:
            now = hashlib.sha256(safe_read_bytes(root, f".jobs/{job['plugin']}/{source}", limit=MAX_FILE_BYTES)).hexdigest()
        except FileNotFoundError:
            now = ""
        except (TooBig, OSError, UnsafePath, ValueError):        # what is there is not known
            now = None
        begun[target] = _leads(doc_lead.job_begins, name, target, job["plugin"], now, resumed)
    return begun


def _publish(name: str, root: Path, job: dict, begun: dict[str, str] = {}) -> list[str]:
    """After a successful run: each declared source that changed since it was last published, copied onto its notes/
    target atomically (never a half-written note for a cycle to read). The targets published; a problem reaches the
    instance's inbox once (until it changes). `begun`: as _publishing gave it."""
    plugin = job["plugin"]
    e = entry(name, plugin)
    if not job["publishes"]:
        if e.get("publishing"):
            _update(name, plugin, publishing=None, standing=None)
        return []
    last = e.get("published") if isinstance(e.get("published"), dict) else {}
    # {target: the digests it was about to have}, kept until what is published is said, below. Found here only after a kill:
    # the target may have that text already, and then what was published last is not there any more
    unsure = dict(e["publishing"]) if isinstance(e.get("publishing"), dict) else {}
    from . import archive, doc_lead, docs
    unsure = {t: d for t, d in unsure.items() if t in job["publishes"]}
    # {target: {digest: the file that was there just before it}}: while it still is, that text never got there
    stood = {t: dict(m) for t, m in (e.get("standing") or {}).items() if t in unsure and isinstance(m, dict)}
    now, done, problems = {}, [], []

    def doubts() -> dict:
        left = {t: d for t, d in unsure.items() if d}
        return {"publishing": left or None, "standing": {t: {d: stood[t][d] for d in left[t] if d in stood[t]}
                                                         for t in left if t in stood} or None}

    def said(target: str) -> None:                               # at once: the next one may take long, or be killed
        unsure.pop(target, None)
        _update(name, plugin, published={**last, **now}, **doubts())
    for target, source in job["publishes"].items():
        if target in last:
            now[target] = last[target]
        try:
            data = safe_read_bytes(root, f".jobs/{plugin}/{source}", limit=MAX_FILE_BYTES)
        except FileNotFoundError:
            _leads(doc_lead.job_over, name, target, plugin)
            continue   # nothing to publish yet
        except TooBig:
            problems.append(f"{target}: its source .jobs/{plugin}/{source} is over {MAX_FILE_BYTES // 1024} KB")
            continue
        except (OSError, UnsafePath) as err:
            problems.append(f"{target}: its source .jobs/{plugin}/{source} cannot be read ({err})")
            continue
        digest = hashlib.sha256(data).hexdigest()
        # A run that was killed may have put this very text there. What stands there now is neither that, nor the file that
        # stood there before it: someone changed it since, and this text was published
        was = stood.get(target, {}).get(digest)
        if last.get(target) != digest and digest in unsure.get(target, []) and _document(target) not in doc_lead.leading(name) \
                and (stands := _stands(root, target)) != digest \
                and (was is not None or stands not in (*unsure[target], last.get(target, "none"))) \
                and (now_there := _standing(root, target)) != was and (was, now_there) != ("", "none"):
            if stands:
                now[target] = digest
                said(target)
            _leads(doc_lead.job_over, name, target, plugin)
            continue
        # Of a document that the archive leads nothing is replaced: what goes in there is compared with what it holds
        if last.get(target) == digest and not (target in unsure and (_document(target) in doc_lead.leading(name)
                                                                     or (stands := _stands(root, target)) in unsure[target])):
            if target in unsure and stands:                      # someone changed it since: what it has from now on is theirs
                said(target)
            _leads(doc_lead.job_over, name, target, plugin)
            continue
        held, before = unsure.get(target, []), stood.get(target, {})
        try:
            stood[target] = {**before, digest: _standing(root, target)}
            unsure[target] = [*(d for d in held if d != digest), digest][-20:]
            _update(name, plugin, publishing=unsure, standing=stood)
            _put_document(name, root, target, data, plugin, last.get(target, ""), begun.get(target, ""))
        except (OSError, UnsafePath, docs.Refused, archive.Refused) as err:
            if _document(target) not in doc_lead.leading(name):
                unsure[target], stood[target] = held, before     # it is not there: only a kill leaves that unknown
            problems.append(f"{target}: not written ({err})")
            continue
        now[target], done = digest, done + [target]
        said(target)
        _leads(doc_lead.job_over, name, target, plugin)
    key = hashlib.sha256("\n".join(problems).encode()).hexdigest()[:16] if problems else None
    _update(name, plugin, published=now, publish_problem=key, **doubts())
    if problems and key != e.get("publish_problem"):
        _deliver(name, "scheduler", f"My scheduled job {plugin} ran, but did not publish:\n\n"
                 + "\n".join(f"- {p}" for p in problems))
    return done


def _document(target: str) -> str:
    """The path in notes/docs/ of a document, "" for any other file."""
    from . import docs
    try:
        return docs._rel(target) if target.startswith(docs.DIR + "/") else ""
    except docs.Refused:
        return ""


def _put_document(name: str, root: Path, target: str, data: bytes, plugin: str, before: str, run: str = "") -> None:
    """The target's new text. One that the archive leads gets it there (doc_lead.publish). In any other document what
    stands there, perhaps a cycle's draft, is a version first."""
    from . import doc_history, doc_lead, docs
    if rel := _document(target):
        _pick_up(name, root, target, lambda sha: doc_history.holds(name, rel, sha))
    with doc_lead.steady(name) if rel else contextlib.nullcontext():     # nor does it begin to lead before the file is there
        if not (rel and doc_lead.publish(name, rel, data, plugin, before, run)):
            _put_file(name, root, target, rel, data, plugin, before)


def _put_file(name: str, root: Path, target: str, rel: str, data: bytes, plugin: str, before: str) -> None:
    from . import doc_history, docs
    if rel:
        with contextlib.suppress(docs.Refused):        # a link or a folder there: the replacement says what is wrong
            if (sha := docs.digest(name, rel)) is not None:
                doc_history.observe(name, {rel: sha})
        # What it replaces goes only when it is a version, or the job's own text: a draft too big for history, one that
        # was written just now, stay beside it
        known = lambda sha: sha == before or doc_history.holds(name, rel, sha)
        if kept := _replace_beneath(root, target, data, known):
            log(f"{name}: {plugin} published {target}; what stood there was no version yet: it is {kept} now")
        with contextlib.suppress(docs.Refused):
            doc_history.observe(name, {rel: hashlib.sha256(data).hexdigest()})
    else:
        _replace_beneath(root, target, data)


PUBLISH = ".shaft-publish-"


def _pick_up(name: str, root: Path, rel: str, known) -> None:
    """A publisher killed just after the two files changed places left what stood at rel under its own temporary name. It
    may be the only copy: out in the open, unless it is known."""
    from . import doc_lead
    parts = Path(rel).parts
    try:
        fd = dir_beneath(root, parts[:-1])
    except (OSError, UnsafePath):                      # no folder yet
        return
    try:
        for left in os.listdir(fd):
            if not left.startswith(mine := f".{parts[-1]}{PUBLISH}"):
                continue
            try:
                age = time.time() - os.stat(left, dir_fd=fd, follow_symlinks=False).st_ctime
                if age > (-60 if _gone(left.removeprefix(mine).partition("-")[0]) else 3600):
                    if kept := doc_lead.keep_unknown(fd, left, rel, known):
                        log(f"{name}: a publication of {rel} was cut short; what stood there is {kept} now")
            except OSError as e:                       # never in the way of the next publication
                log(f"{name}: {left}, beside {rel}, could not be looked at: {e}")
    finally:
        os.close(fd)


def _gone(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except (ValueError, OverflowError, ProcessLookupError):
        return True
    except OSError:
        pass
    return False


def _stands(root: Path, rel: str) -> str:
    """The digest of a file, "none" when there is none, "" when it cannot be read."""
    try:
        return hashlib.sha256(safe_read_bytes(root, rel, limit=MAX_FILE_BYTES)).hexdigest()
    except FileNotFoundError:
        return "none"
    except (TooBig, OSError, UnsafePath):
        return ""


def _standing(root: Path, rel: str) -> str:
    """The very file there: its text, and that it is not another with the same text. "" as _stands."""
    digest = _stands(root, rel)
    if digest in ("", "none"):
        return digest
    parts = Path(rel).parts
    try:
        fd = dir_beneath(root, parts[:-1])
        try:
            st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        finally:
            os.close(fd)
    except (OSError, UnsafePath):
        return ""
    return f"{digest} {st.st_ino} {st.st_mtime_ns}"


def _replace_beneath(root: Path, rel: str, data: bytes, known=None) -> str | None:
    """root/rel replaced by `data` in one rename, through its folder's descriptor (made if missing, no link followed on
    the way; a link at rel is replaced itself, never followed). `known`: as doc_lead.put_in_place, and its answer."""
    parts = Path(rel).parts
    fd = dir_beneath(root, parts[:-1], make=True)
    tmp = f".{parts[-1]}{PUBLISH}{os.getpid()}-{os.urandom(4).hex()}"
    try:
        try:
            if stat.S_ISDIR(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode):
                raise UnsafePath(f"{rel}: a folder stands there")
        except FileNotFoundError:
            pass
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
        try:
            with os.fdopen(out, "wb") as f:
                f.write(data)
            if not known:
                os.rename(tmp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=fd)
            raise
        if known:
            from . import doc_lead
            return doc_lead.put_in_place(fd, tmp, rel, known)
        return None
    finally:
        os.close(fd)


def _stem(stamp: datetime, sender: str) -> str:
    return f"{stamp:%Y%m%d-%H%M%S-%f}-from-{sender.replace(' ', '-')}"


def _deliver(name: str, sender: str, text: str, stamp: datetime | None = None,
             attachments: list[dict] | None = None) -> Path:
    from . import messages
    stamp = stamp or datetime.now()
    path = safe_write(instance_root(name), f"inbox/{_stem(stamp, sender)}.md",
                      f"From: {sender} (my own scheduled job, run by the supervisor)\nTo: {name}\nKind: job\n"
                      f"Date: {stamp:%Y-%m-%d %H:%M}\n\n{text.strip()}\n")
    messages.record(SUP_DIR, path, sender, name, "job", stamp, text, attachments)
    return path


def _log_row(name: str, row: dict) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    with (_dir() / f"{name}.jsonl").open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


# -- waking ----------------------------------------------------------------------------------------------------------------
def request_wake(name: str, plugin: str, not_before: datetime | None = None, *, now: bool = False) -> None:
    """Kept once: several requests before the instance is idle make one wake, not a queue. `plugin`: the job that asked,
    or an event (autonomy.event_wake: "message from wisp", "commitment c… due") — an event's name has a space.
    `not_before`: the earliest the wake can start. For a paced message from another instance, this is one wake
    interval after the recipient's last cycle started. A request without it makes the wake due now.
    `now` also asks the scheduler to check before its next poll. It stays set until the wake is taken.
    `last` records when the latest request came. A cycle that began after it has seen what it asked for (tick)."""
    stamp = datetime.now().isoformat(timespec="seconds")
    with _editing_state() as st:
        new = name not in st.setdefault("wake", {})
        req = st["wake"].setdefault(name, {"since": stamp, "by": []})
        req["last"] = stamp
        if plugin not in req["by"]:
            req["by"].append(plugin)
        if now:
            req["now"] = True
        if req.get("now") or not_before is None:
            req.pop("not_before", None)
        elif new or req.get("not_before"):
            at = not_before.isoformat(timespec="seconds")
            req["not_before"] = min(at, req.get("not_before") or at)


def take_wake(name: str, only: dict | None = None) -> dict | None:
    """`only`: the request as it was when its fate was decided. One somebody has added to since is left pending."""
    with _editing_state() as st:
        if only is not None and st.get("wake", {}).get(name) != only:
            return None
        req = st.get("wake", {}).pop(name, None)
    return req


def drop_wake(name: str, plugin: str) -> None:
    """Take back one asker's request; the wake stays while another asked for it too."""
    if plugin not in (pending_wakes().get(name) or {}).get("by", []):
        return
    with _editing_state() as st:
        req = st.get("wake", {}).get(name)
        if req and plugin in req["by"]:
            req["by"].remove(plugin)
            if not req["by"]:
                del st["wake"][name]


def pending_wakes() -> dict[str, dict]:
    return dict(_load_state().get("wake", {}))


def _wakers(by: list[str]) -> str:
    """'its job(s) watcher; message from wisp': who asked for a wake, jobs and events (request_wake) apart."""
    plugins, events = [b for b in by if " " not in b], [b for b in by if " " in b]
    return "; ".join(([f"its job(s) {', '.join(plugins)}"] if plugins else []) + events)


def quiet_jobs(name: str) -> set[str]:
    """Only known, declared quiet jobs suppress a timed wake; unavailable declarations suppress nothing."""
    try:
        own, _ = declared(name)
    except (Exception, SystemExit):
        return set()
    return {j["plugin"] for j in own if not j["can_wake"]}


def inbox_can_wake(name: str, file: str, quiet: set[str] | None = None) -> bool:
    """Mail from declared quiet jobs does not trigger wakes."""
    match = re.fullmatch(r"\d{8}-\d{6}-\d{6}-from-job-(.+)\.md", file)
    return match is None or match[1] not in (quiet_jobs(name) if quiet is None else quiet)


def results_since(name: str, since: datetime, quiet: set[str] | None = None) -> int:
    """Runs that delivered or published after `since`, excluding only currently declared quiet jobs."""
    quiet = quiet_jobs(name) if quiet is None else quiet
    cut = since.isoformat(timespec="seconds")
    return sum(1 for r in _rows(name, 500) if r.get("plugin") not in quiet and "fixed" not in r
               and (r.get("delivered") or r.get("published")) and _known(r) > cut)


# -- what the scheduler does each tick ---------------------------------------------------------------------------------
def tick(children: dict, now: datetime, start, names: list[str], awake_of) -> None:
    """Start due jobs (never one whose previous run is still going: skipped, logged) and the wakes jobs asked for.
    `start(args)` starts a child; `children` maps job keys to (process, started)."""
    from . import spoken_work
    from .core import paused
    for name in names:
        if paused(name) or jobs_off(name) or f"battery {name}" in children:   # an exam restores the real folder
            continue
        try:
            jobs, problems = declared(name)
        except OSError:
            continue
        report_problems(name, problems)
        long_running = any(f"job {name} {j['plugin']}" in children for j in jobs if j["long"])
        for job in jobs:
            key = f"job {name} {job['plugin']}"
            if not due(name, job, now):
                continue
            if key in children:
                _update(name, job["plugin"], last_start=now.isoformat(timespec="seconds"))   # a full interval later
                _log_row(name, {"ts": now.isoformat(timespec="seconds"), "plugin": job["plugin"], "skipped":
                                "its previous run is still going"})
                log(f"{name}: job {job['plugin']} skipped — its previous run is still going")
                continue
            if job["long"] and long_running:
                continue   # one long job at a time per instance: still due, it starts once the other has ended
            children[key] = (start(["job", "run", name, job["plugin"]]), time.monotonic())
            long_running = long_running or job["long"]
    from .autonomy import _state as schedule
    cycles = schedule().get("cycles") or {}
    for name, req in pending_wakes().items():
        if name not in names and not (INSTANCES / name / "shaft").is_dir():   # deleted (shaft delete)
            take_wake(name)
            continue
        if paused(name):
            take_wake(name)
            log(f"{name}: wake asked by {_wakers(req['by'])} dropped — {name} is paused")
            continue
        if f"wake {name}" in children or awake_of(name):
            continue   # kept: it starts a cycle once the instance is idle
        if (cycles.get(name) or "") > req.get("last", req["since"]):
            # A cycle began after the last request (a timed wake, `shaft live`): it saw what was asked for. Without
            # this, a deferred request (not_before) or one kept while that cycle ran woke the instance again for it.
            if take_wake(name, only=req):
                log(f"{name}: wake asked by {_wakers(req['by'])} dropped — its cycle at {cycles[name][11:16]} came after")
            continue
        if req.get("not_before") and now.isoformat(timespec="seconds") < req["not_before"]:
            continue   # kept: paced (request_wake's not_before)
        if spoken_work.done(name, req["by"]):
            if take_wake(name, only=req):   # a request added while the inbox was read still gets its cycle
                log(f"{name}: wake asked by {_wakers(req['by'])} dropped — already done by the cycle that was running")
            continue
        taken = take_wake(name)
        if taken is None:
            continue
        from .autonomy import record
        record("wake", name)   # counts as its wake: the next scheduled one is a full interval later
        log(f"{name}: woken by {_wakers(taken['by'])} (asked since {taken['since']})")
        children[f"wake {name}"] = (start(["wake", name]), time.monotonic())


# -- what the operator and the instance see --------------------------------------------------------------------------------
def _parsed(lines: list[str]) -> list[dict]:
    """Run-log rows, skipping a line that is not a dated row (a torn write must not break the record)."""
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("ts"), str) and isinstance(row.get("plugin"), str):
            rows.append(row)
    return rows


def _known(row: dict) -> str:
    """When an outcome became known: repair timestamp, run completion, or start plus duration."""
    if "fixed" in row:
        return row["ts"]
    if isinstance(row.get("done"), str):
        return row["done"]
    try:
        return (datetime.fromisoformat(row["ts"]) + timedelta(seconds=float(row.get("seconds") or 0))
                ).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError):   # a corrupt duration: known from its start
        return row["ts"]


def _rows(name: str, limit: int | None, before: datetime | None = None) -> list[dict]:
    """The job log, oldest first. Limit the tail if requested, or read all outcomes known before a replay."""
    path = _dir() / f"{name}.jsonl"
    lines = jsonl_lines(path.read_text(errors="replace")) if path.is_file() else []
    if before is None:
        return _parsed(lines if limit is None else lines[-limit:])
    cut = before.isoformat(timespec="seconds")
    return [r for r in _parsed(lines) if _known(r) < cut]


def _report_intermittent(name: str, row: dict, timeout: int) -> None:
    """Tell the instance about a job that fails now and then: one that timed out 37 of 238 runs, never 3 in a row,
    was never reported by the in-a-row message (review 2026-12-17). At most once a day per job."""
    plugin = row["plugin"]
    now = time.time()
    last_report = entry(name, plugin).get("last_intermittent_report")
    if last_report is not None and now - last_report < INTERMITTENT_COOLDOWN:
        return
    recent = [r for r in _rows(name, None)
              if r.get("plugin") == plugin and r.get("hash") == row["hash"]
              and "fixed" not in r and not (r.get("resuming") or r.get("skipped") or r.get("refused"))
              and (r.get("timed_out") or r.get("exit") is not None)][-INTERMITTENT_WINDOW:]
    timeouts = sum(bool(r.get("timed_out")) for r in recent)
    exits = sum(not r.get("timed_out") and r["exit"] != 0 for r in recent)
    failures = timeouts + exits
    if failures >= INTERMITTENT_REPORT:
        _deliver(name, "scheduler", f"My scheduled job {plugin} failed {failures} out of its last {len(recent)} runs "
                                    f"({timeouts} timed out, {exits} exited non-zero). Timeout in use is {timeout} s. "
                                    f"Last error:\n\n```\n{row['error'][-1500:]}\n```")
        _update(name, plugin, last_intermittent_report=now)


def _entry_then(rows: list[dict], plugin: str, job_hash: str) -> dict:
    """A job's state as the log rows left it — what entry() held at that moment (the state file keeps only now):
    the same transitions as run(), a failure count restarting when the schedule changed. Rows logged before
    2026-10-25 carry no schedule hash: they count as the schedule declared then."""
    e = {"last_ok": None, "fails": 0, "hash": None, "last_error": None, "status": None, "duplicates": 0}
    for r in rows:
        if r.get("plugin") != plugin or r.get("skipped"):
            continue
        h = r.get("hash") or job_hash
        if "fixed" in r:
            if e["hash"] == h:
                e.update(fails=0, last_error=None, status="fixed")
        elif r.get("refused"):
            e.update(last_error=r["refused"], status="refused")
        elif r.get("exit") == 0 and not r.get("timed_out"):
            if r.get("duplicate"):
                e["duplicates"] = int(e.get("duplicates") or 0) + 1
            e.update(last_ok=r["ts"], fails=0, hash=h, last_error=None, status="done")
        elif r.get("resuming"):   # a long job stopped after saving its place: not a failure
            n = int(r.get("resumed") or 0) + 1
            e.update(hash=h, status=f"resuming {n} of {max(n, LONG_RESUMES)}")
        else:
            e.update(fails=(e["fails"] if e["hash"] == h else 0) + 1, hash=h, last_error=r.get("error"),
                     status="gave up" if r.get("gave_up") else "failed")
    return e


def _running(e: dict) -> bool:
    """A run of the job is going now: its process is alive (a scheduler restart kills it without clearing the mark)."""
    try:
        return bool(e.get("running")) and isinstance(e.get("pid"), int) and (os.kill(e["pid"], 0) or True)
    except OSError:
        return False


def _listing_run(row: dict) -> dict | None:
    if "fixed" in row:
        return None
    if row.get("refused"):
        outcome = "refused"
    elif row.get("skipped"):
        outcome = "skipped"
    elif row.get("resuming"):
        outcome = "stopped"
    elif row.get("timed_out") or row.get("exit") is not None:
        outcome = "failed" if row.get("timed_out") or row["exit"] != 0 else "ok"
    else:
        return None
    try:
        seconds = float(row.get("seconds"))
        if not math.isfinite(seconds):
            seconds = None
    except (TypeError, ValueError, OverflowError):
        seconds = None
    published = row.get("published")
    error = row.get("error") or row.get("refused") or row.get("skipped")
    return {"at": row["ts"], "outcome": outcome, "seconds": seconds,
            "delivered": bool(row.get("delivered")), "woke": bool(row.get("wake")),
            "published": [p for p in published if isinstance(p, str)] if isinstance(published, list) else [],
            "error": error[:200] if isinstance(error, str) else None}


def listing(name: str, now: datetime | None = None, runs: int = 10) -> dict:
    """Structured live job state and per-plugin run history for the native apps."""
    root = instance_root(name)
    changing_now = uncommitted(root)
    if changing_now is None:   # declared() then runs no job either: say so rather than show an empty schedule
        raise RuntimeError("git cannot tell which plugins are committed, so no scheduled job runs now")
    declared_jobs, problems = declared(name, root)
    off = jobs_off(name)
    history = {}
    for row in _rows(name, None):
        if (run := _listing_run(row)) is not None:
            history.setdefault(row["plugin"], []).append(run)
    result = []
    for job in declared_jobs:
        plugin = job["plugin"]
        try:
            e = entry(name, plugin)
        except (AttributeError, TypeError, ValueError):
            e = {}
        fails = e.get("fails") if e.get("hash") == job["hash"] else 0
        if type(fails) is not int or fails < 0:
            fails = 0
        # A day of back-off is reached well before 20 failures, even at a one-minute base.
        delay = interval(job, {**e, "fails": min(fails, 20)})
        last_start = e.get("last_start")
        last_start = last_start if isinstance(last_start, str) and last_start else None
        next_run = None
        resuming = bool(job["long"] and e.get("resume") and e.get("hash") == job["hash"])
        if last_start and (not resuming or e.get("status") == "refused"):
            if resuming:
                from .runner import REFUSAL_RETRY
                delay = REFUSAL_RETRY
            try:
                next_run = (datetime.fromisoformat(last_start) + delay).isoformat(timespec="seconds")
            except (ValueError, OverflowError):
                pass
        running_since = None
        if isinstance(e.get("running"), str) and type(e.get("pid")) is int and e["pid"] > 0:
            try:
                if _running(e):
                    running_since = e["running"]
            except OverflowError:
                pass
        state = ("off" if off else "running" if running_since else "resuming" if resuming else
                 "failing" if fails else "not run yet" if not last_start else "ok")
        try:
            manifest = json.loads(_manifest_text(name, plugin))
            description = manifest.get("description") if isinstance(manifest, dict) else None
        except (OSError, ValueError):
            description = None
        description = " ".join(description.split()) if isinstance(description, str) else ""
        if len(description) > 300:
            description = description[:299] + "…"
        plugin_runs = history.get(plugin, [])
        # last_start also moves when a run is skipped (the previous one still going): the last run is the log's.
        ran = [r["at"] for r in plugin_runs if r["outcome"] in ("ok", "failed", "stopped")]
        recent = [r for r in plugin_runs if r["outcome"] in ("ok", "failed")][-50:]
        last_ok, last_error = e.get("last_ok"), e.get("last_error")
        result.append({"plugin": plugin, "description": description,
                       "every_minutes": job["every_minutes"], "now_every_minutes": int(delay.total_seconds() // 60),
                       "can_wake": job["can_wake"], "long": job["long"], "publishes": sorted(job["publishes"]),
                       "last_run": ran[-1] if ran else last_start, "last_ok": last_ok if isinstance(last_ok, str) else None,
                       "next_run": next_run, "running_since": running_since, "fails": fails,
                       "last_error": last_error[:500] if isinstance(last_error, str) else None, "state": state,
                       "recent": {"runs": len(recent), "failed": sum(r["outcome"] == "failed" for r in recent)},
                       "runs": list(reversed(plugin_runs))[:max(0, runs)]})
    changing = [p for p in sorted(changing_now) if '"schedule"' in _manifest_text(name, p)]
    return {"jobs_off": off, "jobs": result, "not_run": problems, "changing": changing}


def describe(name: str, limit: int = 20, as_of: datetime | None = None, root: Path | None = None) -> str:
    """The jobs an instance declared, their state and recent runs. `as_of` and `root` (a trial replay): the record as
    it stood when the replayed cycle began — its declared jobs from the replay's copy, their state and runs from the
    run log before then — in the same shape as a live answer, so nothing in it says it is a replay."""
    return _describe(name, limit, as_of, root)


def _describe(name: str, limit: int, as_of: datetime | None, root: Path | None, simulated=()) -> str:
    root = Path(root or instance_root(name))
    try:
        jobs, problems = declared(name, root, committed=as_of is not None)
    except OSError:
        return f"{name}: no folder"
    rows = _rows(name, limit, as_of) + list(simulated)
    lines = [f"{name}: jobs {'OFF (shaft jobs ' + name + ' on)' if jobs_off(name) else 'on'}"]
    from . import work_groups
    grouped = work_groups.resolve(name, {"job:" + j["plugin"]: j for j in jobs}) if as_of is None else {}
    for j in jobs:
        group = grouped.get("job:" + j["plugin"], {}).get("group")
        e = entry(name, j["plugin"]) if as_of is None else _entry_then(rows, j["plugin"], j["hash"])
        state = (f"last ok {e['last_ok']}" if e.get("last_ok") else "not run yet")
        if e.get("fails") and e.get("hash") == j["hash"]:
            state += f" · {e['fails']} failure(s) in a row, now every {int(interval(j, e).total_seconds() // 60)} min"
        if e.get("duplicates"):
            state += f" · {e['duplicates']} duplicate(s) not delivered"
        # status: running now, or (a long job) how its last run ended — done, resuming n of N, gave up
        status = (f"running since {e['running']}" if as_of is None and _running(e) else
                  e.get("status") if j["long"] and e.get("status") and e.get("hash") == j["hash"] else "")
        args = json.dumps(j["args"], ensure_ascii=False)
        lines.append(f"  {j['plugin']}: every {j['every_minutes']} min{' · long' if j['long'] else ''}"
                     f"{' · can wake' if j['can_wake'] else ''} · {state}" + (f" · {status}" if status else "")
                     + f" · args {args if len(args) <= 200 else args[:200] + '…'}"
                     + (f" · publishes {', '.join(j['publishes'])}" if j["publishes"] else "")
                     + (f", group {group['name']}" if group else "")
                     + (f"\n    last error: {e['last_error'][:200]}" if e.get("last_error") else ""))
    lines += [f"  not run: {p}" for p in problems]
    if as_of is None:   # what is changing or waiting now: a replay's moment has passed, and neither is recorded
        changing = uncommitted(root) or set()
        lines += [f"  {p}: being changed (not committed yet) — runs once its cycle commits it"
                  for p in sorted(changing) if '"schedule"' in _manifest_text(name, p)]
    if not jobs and not problems:
        lines.append("  (no plugin has a schedule)")
    if as_of is None and (req := pending_wakes().get(name)):
        lines.append(f"  wake asked by {_wakers(req['by'])} since {req['since']} (starts once it is idle"
                     + (f", not before {req['not_before'][11:16]})" if req.get("not_before") else ")"))
    if rows:
        lines.append("  recent runs:")
        for r in rows[-limit:]:
            what = (f"marked fixed — {r['fixed']}" if "fixed" in r else
                    f"refused — {r['refused']}" if r.get("refused") else
                    f"skipped ({r['skipped']})" if r.get("skipped") else
                    f"{'ok' if r.get('exit') == 0 else 'stopped' if r.get('resuming') else 'FAILED'} {r.get('seconds')}s"
                    + (f" (resume {r['resumed']})" if r.get("resumed") else "")
                    + (", gave up" if r.get("gave_up") else "")
                    + (f", delivered {r.get('out_chars')} chars" if r.get("delivered") else
                       ", same message as last time, not delivered" if r.get("duplicate") else "")
                    + (f", published {', '.join(map(str, r['published']))}" if isinstance(r.get("published"), list)
                       else "")
                    + (", woke me" if r.get("wake") else "") + (f" — {r['error'][:120]}" if r.get("error") else ""))
            lines.append(f"    {r['ts']} {r['plugin']}: {what}")
    return "\n".join(lines)

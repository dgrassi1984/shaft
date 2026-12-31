"""Trials: an instance tests a change to its own code or prompts before it keeps it.

The instance stages a change and calls the broker's `trial` tool (request). The supervisor freezes the instance's
committed code (A) and the change applied to it (B), runs the test gate on B, and picks N past autonomous cycles.
For each it rebuilds the instance's state at the moment that cycle began (reconstruct: its git branch and its mind
store at that moment, plus the inbox it read) and runs the cycle twice from that same state — once with A, once with B — in
scratch copies outside the instance's folder, under the same sandbox, through a ReplayBroker that carries out no
writes (replay_arm). A judge who is not told which run is which compares each pair, effectiveness first, in both
orders (judge_pair); the verdict — better / worse / no clear difference, by a sign test — goes to the instance's
inbox. The instance decides whether to adopt the change; if the files it keeps match the trial's exactly,
probation knows the verdict (match).

Trials on the local model never take an instance's time ("this should not cannibalise its
time. Otherwise, it can use Mimo"): a pair runs on the local model only while nothing else needs it, and is killed
and requeued the moment a cycle, a sleep or a conversation does; pairs still waiting after SHAFT_TRIAL_LOCAL_WAIT_H
(or preempted twice) run on SHAFT_TRIAL_FALLBACK_MODEL. The work is done by work(), which the scheduler starts.

"""
from __future__ import annotations

import base64
import difflib
import fcntl
import hashlib
import io
import json
import os
import random
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timedelta
from math import comb
from pathlib import Path

from . import gate, localmodel, mind
from .core import (jsonl_lines, CYCLE_TIMEOUT_S, DOCS_COPY, HOME, LLM_PORTS, MEMORY_CACHES, MIND_PATHS, PROJECT, SLEEP_TIMEOUT_S, SUP_DIR,
                   TreeTooBig, UnsafePath,
                   NO_FALLBACK, fallback_model, instance_model, contained, copy_beneath, dollars, hours, knob, list_beneath, log, positive_int,
                   read_tree, reserved, safe_read, safe_read_bytes, safe_write, secrets_env, whole)

TRIALS_PER_DAY, TRIALS_PER_DAY_SRC = knob(
    "SHAFT_TRIALS_PER_DAY", "2", whole, "trials an instance may ask for per day (the operator's are not counted)",
    group="Trials", services=("runs", "api", "scheduler", "web"))
DAILY_USD, DAILY_USD_SRC = knob(
    "SHAFT_TRIAL_DAILY_USD", "3", dollars, "dollars per day an instance's own trials may spend on cloud models",
    group="Trials", services=("runs", "api", "scheduler", "web"))
LOCAL_UNITS_PER_DAY, LOCAL_UNITS_SRC = knob(
    "SHAFT_TRIAL_LOCAL_UNITS_PER_DAY", "24", whole, "replayed cycles per day an instance's own trials may run on the "
    "local model; past it they run on the fallback model", group="Trials", services=("runs", "scheduler"))
N_MAX, N_MAX_SRC = knob(
    "SHAFT_TRIAL_N_MAX", "10", positive_int, "the most replay units per arm across all past states (live cycles and sleeps)",
    group="Trials", services=("runs", "api"))
LOCAL_WAIT_H, LOCAL_WAIT_SRC = knob(
    "SHAFT_TRIAL_LOCAL_WAIT_H", "6", hours, "hours a trial waits for the local model's idle time before it runs on the "
    "fallback model", group="Trials", services=("runs", "scheduler"))
FALLBACK_MODEL, FALLBACK_SRC = knob(
    "SHAFT_TRIAL_FALLBACK_MODEL", "openrouter/xiaomi/mimo-v2.6-pro", fallback_model, "the cloud model a local-model "
    "trial runs on when the local model stays busy, or none: its pairs wait for the local model, and a trial or probe "
    "that needs a cloud model is refused", group="Trials", services=("runs", "scheduler"))
PARALLEL, PARALLEL_SRC = knob(
    "SHAFT_TRIAL_PARALLEL", "3", positive_int, "replayed cycles a cloud-model trial runs at once", group="Trials",
    services=("runs",))
N_DEFAULT, N_MIN, EXTEND_BY = 6, 2, 4
ALPHA = 0.1                    # one-sided sign test on the states that were not ties (decision D5)
STALE_H = 48                   # a trial still unfinished after this is concluded with the pairs it has
LOCAL_UNIT_S = 900             # a local pair needs the model this long free ahead (≈1.5 × a measured cycle)
PREEMPT_AHEAD_S = 90           # a local run is stopped this long before a wake or the sleep comes due
TARGETS = ("shaft/", "plugins/", "skills/", "tests/")
# What an arm's code is: the gate's code paths plus config.env, which carries the arm's model and settings.
# The gate no longer counts config.env as code (the operator edits it too; the instance only via set_config),
# but an arm still runs with — and a trial still refuses to change — the config it was committed with.
CODE = (*gate.CODE_PATHS, "config.env")
# mail/, gdrive/, gchat/ and messenger/: downloads from the operator's accounts are copies, not state: never in the judge's diff.
# .browser/: a browser profile a replay's `run` created — cookies, never shown to the judge.
# shaft-docs/: the supervisor's copy of SHAFT's docs, staged at the replay's start (runner.stage_docs) — not its work.
NOT_STATE = ("logs", ".tmp", "secrets", "__pycache__", ".venv", ".uv", "mail", "gdrive", "gchat", "messenger", ".browser", DOCS_COPY)
LEDGER = SUP_DIR / "trial_usage.jsonl"


class TrialError(Exception):
    pass


# -- storage ---------------------------------------------------------------------------------------------
def _dir(name: str, tid: str = "") -> Path:
    return SUP_DIR / "trials" / name / tid if tid else SUP_DIR / "trials" / name


def load(name: str, tid: str) -> dict:
    return json.loads((_dir(name, tid) / "trial.json").read_text())


def save(t: dict) -> None:
    d = _dir(t["instance"], t["id"])
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "trial.json.tmp"
    tmp.write_text(json.dumps(t, indent=1, ensure_ascii=False))
    os.replace(tmp, d / "trial.json")


def all_trials(name: str | None = None) -> list[dict]:
    base = SUP_DIR / "trials"
    paths = sorted(base.glob(f"{name or '*'}/t-*/trial.json")) if base.is_dir() else []
    out = []
    for p in paths:
        try:
            out.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda t: t["created"])


def _files(name: str, tid: str, which: str) -> dict[str, bytes | None]:
    """The frozen code of one side: base (A) or candidate (the change: None = the file is deleted)."""
    d = _dir(name, tid) / which
    meta = json.loads((d / "files.json").read_text())
    return {rel: (None if blob is None else (d / blob).read_bytes()) for rel, blob in meta.items()}


def _freeze(name: str, tid: str, which: str, files: dict[str, bytes | None]) -> None:
    d = _dir(name, tid) / which
    d.mkdir(parents=True, exist_ok=True)
    meta = {}
    for i, (rel, data) in enumerate(sorted(files.items())):
        if data is None:
            meta[rel] = None
        else:
            (d / f"{i:04d}").write_bytes(data)
            meta[rel] = f"{i:04d}"
    (d / "files.json").write_text(json.dumps(meta, indent=1))


def _sha(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _write_atomic(path: Path, text: str) -> None:
    """Replace `path` whole: a pass killed mid-write leaves the previous copy, never a truncated one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _read_json(path: Path):
    """A saved arm or pair cache; None when missing or unreadable (then it is not reused: both arms run again)."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        if path.exists():
            log(f"trial: {path} unreadable ({type(e).__name__}: {e}); not reused")
        return None


def _cache_json(value):
    """The pair's read cache as JSON: bytes (an HTTP body, a mail attachment) as base64, tuples as lists."""
    if isinstance(value, bytes):
        return {"__b64__": base64.b64encode(value).decode()}
    if isinstance(value, (list, tuple)):
        return [_cache_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _cache_json(v) for k, v in value.items()}
    return value


def _cache_value(value):
    if isinstance(value, dict):
        if set(value) == {"__b64__"}:
            return base64.b64decode(value["__b64__"])
        return {k: _cache_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_cache_value(v) for v in value]
    return value


def _ledger(row: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **row}) + "\n")


def usage_today(name: str, until: datetime | None = None) -> dict:
    """What the instance's trials spent today: dollars, local-model runs, trials started (operator trials excluded)."""
    today = (until or datetime.now()).date().isoformat()
    usd, local = 0.0, 0
    if LEDGER.exists():
        for line in jsonl_lines(LEDGER.read_text()):
            r = json.loads(line)
            if r.get("instance") == name and r["ts"].startswith(today) and r.get("by") != "operator" \
                    and (until is None or datetime.fromisoformat(r["ts"]) < until):
                usd += r.get("usd") or 0.0
                local += 1 if r.get("kind") == "arm" and r.get("model") == "local" else 0
    started = sum(1 for t in all_trials(name) if t["created"].startswith(today) and t["by"] == "instance"
                  and (until is None or datetime.fromisoformat(t["created"]) < until))
    return {"usd": usd, "local_units": local, "started": started}


# -- git: the instance's branch, read-only ---------------------------------------------------------------
def _git(project: Path, *args: str, check: bool = True, binary: bool = False):
    r = subprocess.run(["git", "-C", str(project), "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                        *args], capture_output=True, text=not binary)
    if check and r.returncode:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        raise TrialError(f"git {' '.join(args[:3])} failed: {err.strip()[:300]}")
    return r


def branch(name: str) -> str:
    return f"instance/{name}"


def committed_code(project: Path, name: str, rev: str = "") -> dict[str, bytes]:
    """The code the instance runs with as committed (passed the gate): every file under CODE at `rev`."""
    rev = rev or branch(name)
    listed = _git(project, "ls-tree", "-r", "-z", "--name-only", rev, "--", *CODE).stdout.split("\0")
    out = {}
    for rel in filter(None, listed):
        if "__pycache__" in rel or rel.endswith(".DS_Store"):
            continue
        out[rel] = _git(project, "show", f"{rev}:{rel}", binary=True).stdout
    return out


def _env(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, eq, value = line.partition("=")
        if eq and key.strip().isidentifier():
            v = value.strip()
            out[key.strip()] = v[1:].split(v[0])[0] if v[:1] in "\"'" and v else v.split("#")[0].strip()
    return out


def model_of(code: dict[str, bytes]) -> dict:
    """Where the code's config.env sends model calls: {'local': bool, 'model', 'port'}."""
    env = _env((code.get("config.env") or b"").decode(errors="replace"))
    base, model = env.get("LLM_BASE_URL", ""), env.get("LLM_MODEL", "")
    if base == "broker":
        return {"local": False, "model": model, "port": None}
    m = re.search(r"//(?:127\.0\.0\.1|localhost):(\d+)", base)
    return {"local": True, "model": model, "port": int(m.group(1)) if m else None}


# -- which past cycles, and the state each began from -----------------------------------------------------
def _episode_files(root: Path):
    """The lines of each memory/episodes/*.jsonl in `root` (the instance's folder, or a replay's copy, which the
    replayed code writes), oldest file first, read without following a link (core.safe_read): they go to judges."""
    for fname in list_beneath(root, "memory/episodes"):
        if fname.endswith(".jsonl"):
            yield jsonl_lines(safe_read(root, f"memory/episodes/{fname}", "", errors="replace"))


def live_episodes(root: Path) -> list[dict]:
    eps = []
    for lines in _episode_files(root):
        for line in lines:
            try:
                ep = json.loads(line)
            except ValueError:
                continue
            if ep.get("kind") == "live" and ep.get("ts"):
                eps.append(ep)
    return eps


def _starts(name: str) -> list[str]:
    """When each live run of the instance started, from the supervisor's own log."""
    path = SUP_DIR / "supervisor.log"
    mark = f"] {name}: start live"
    out = []
    if path.exists():
        with path.open(errors="replace") as f:
            for line in f:
                if mark in line and line.startswith("["):
                    out.append(line[1:20])
    return out


def start_time(name: str, ep: dict, starts: list[str] | None = None) -> datetime | None:
    """When the cycle that wrote `ep` began: the supervisor's last 'start live' before it ended (within a cycle's
    budget plus pauses), else the moment it declared its intent."""
    end = datetime.fromisoformat(ep["ts"])
    for stamp in reversed(starts if starts is not None else _starts(name)):
        t = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        if t <= end:
            return t if end - t <= timedelta(seconds=CYCLE_TIMEOUT_S * 3) else None
    at = (ep.get("intent") or {}).get("at")
    return datetime.fromisoformat(at) if at else None


def state_of(project: Path, name: str, ep: dict, starts: list[str] | None = None) -> dict | None:
    t0 = start_time(name, ep, starts)
    if not t0:
        return None
    # --first-parent: the branch's own line. Without it the walk also reached template commits merged later
    # (`shaft update`), and a template commit dated between the last run and t0 became the start: a replay with
    # the template's tree and an empty mind (found replaying old states).
    commit = _git(project, "log", "-1", "--first-parent", "--format=%H", f"--before={t0:%Y-%m-%dT%H:%M:%S}",
                  branch(name)).stdout.strip()
    if not commit:
        return None
    goal = ((ep.get("intent") or {}).get("goal") or "")[:200]
    state = {"ts": ep["ts"], "t0": t0.isoformat(timespec="seconds"), "start_commit": commit,
             "inbox": list(ep.get("inbox") or []), "original_goal": goal}
    if ep.get("inbox_queued"):
        state["inbox_queued"] = ep["inbox_queued"]
    return state


def mind_rev(project: Path, name: str, state: dict) -> str | None:
    """The mind commit the cycle began with: derived from its stored start (t0), so a trial written before the
    mind left git needs no new field."""
    try:
        return mind.at(name, state["t0"], project)
    except mind.MindError as e:
        raise TrialError(str(e)) from None


def _inbox_text(project: Path, name: str, state: dict, msg: str) -> str | None:
    snapshot = state.get("inbox_queued", {})
    if isinstance(snapshot, dict) and isinstance(snapshot.get(msg), str):
        return snapshot[msg]
    return mind.show(name, "mind", f"memory/messages/{msg}", project)


def reconstruct(project: Path, name: str, state: dict, code: dict[str, bytes | None], dest: Path) -> Path:
    """The instance's folder as it was when the cycle began — the branch at the starting commit, its mind from
    the mind store as of the cycle's start, the messages it found in its inbox — with `code` in place of its
    code. Read-only on both repositories: a replay never writes the mind store."""
    archive = _git(project, "archive", "--format=tar", state["start_commit"], binary=True).stdout
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    for rel in MIND_PATHS:   # a commit from before the cutover still holds a mind: the store's is the one read
        shutil.rmtree(dest / rel, ignore_errors=True)
    rev = mind_rev(project, name, state)
    try:
        mind.archive(name, rev, dest, project)
    except mind.MindError as e:
        raise TrialError(str(e)) from None
    for rel in CODE:
        p = dest / rel
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()
    for rel, data in code.items():
        target = contained(dest, *Path(rel).parts)
        if data is None:
            if target.exists():
                target.unlink()
            continue
        contained(dest, *Path(rel).parent.parts).mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for msg in state.get("inbox", []):
        if "/" in msg or msg.startswith("."):
            continue
        text = _inbox_text(project, name, state, msg)
        if text is not None:
            safe_write(dest, f"inbox/{msg}", text)
    copy_attachments(project / "instances" / name, dest, datetime.fromisoformat(state["t0"]))
    for rel in ("logs", ".tmp"):
        shutil.rmtree(dest / rel, ignore_errors=True)
    (dest / ".tmp").mkdir()
    for rel in MEMORY_CACHES:   # a cache keyed by chunk hash, in whichever format the instance's code writes
        try:
            (dest / rel).write_bytes(safe_read_bytes(project / "instances" / name, rel))
        except (OSError, UnsafePath):
            pass
    return dest


def link_env(dest: Path, real: Path) -> None:
    """The instance's Python environment (.venv/, .uv/) at its usual place in the copy, as links to the real one:
    a replayed `.venv/bin/python …` runs as it did live, and the cycle cannot tell from a missing .venv/ that it is
    a replay. Read-only all the same: the sandbox checks the resolved path, and the real folder is not writable
    from a replay (`_env_reads` only lets it read)."""
    from .pyenv import ENV_DIRS
    real = Path(real).resolve()
    for d in ENV_DIRS:
        if (real / d).is_dir() and not (dest / d).exists() and not (dest / d).is_symlink():
            (dest / d).symlink_to(real / d, target_is_directory=True)


def _came_later(src: Path, batch: str, before: datetime, rel: str) -> bool:
    """Whether rel, in the batch folder, is the full-size copy of a photo that arrived at `before` or after: it follows
    the light copy in its own time, so the original cycle may have had only the light one."""
    if not rel.startswith("original/"):
        return False
    try:
        return os.lstat(src / batch / rel).st_mtime >= before.timestamp()
    except OSError:
        return True


def copy_attachments(src: Path, dest: Path, before: datetime) -> int:
    """Files sent to the instance before `before` (attachments/<from-who>/<YYYYmmdd-HHMMSS…>/): they are versioned
    nowhere (not in git, not in the mind store), and a replay must see the photo the original cycle could look at.
   Later ones are left out, as later mail is. Regular files only: a link is never followed."""
    copied = 0
    for who in list_beneath(src, "attachments"):
        for batch in list_beneath(src, f"attachments/{who}"):
            try:
                stamp = datetime.strptime(batch[:15], "%Y%m%d-%H%M%S")
            except ValueError:
                continue
            if stamp >= before:
                continue
            try:   # through descriptors: nothing reached through a link is copied (core.copy_beneath)
                rel = f"attachments/{who}/{batch}"
                copied += copy_beneath(src, dest / rel, rel=rel,
                                       skip=lambda path, rel=rel: _came_later(src, rel, before, path))
            except (FileNotFoundError, FileExistsError, UnsafePath):
                continue
    return copied


def _talk_ids(root: Path) -> list[str]:
    ids = set()
    for lines in _episode_files(root):
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("talk_id"):
                ids.add(rec["talk_id"])
    return sorted(ids)


def _files_now(root: Path) -> dict[str, bytes]:
    """The replay's files, for its diff (which a judge reads): read through descriptors (core.read_tree), so a link
    the replayed code planted in its copy is never read through."""
    def skip(rel: str) -> bool:
        parts = rel.split("/")
        folded = [p.casefold() for p in parts]
        return folded[0] in NOT_STATE or "__pycache__" in folded or folded[:2] == ["memory", "episodes"]
    return read_tree(root, skip=skip)


def file_diff(before: dict[str, bytes], after: dict[str, bytes], limit: int = 16000) -> str:
    parts, names = [], []
    for rel in sorted(before.keys() | after.keys()):
        a, b = before.get(rel), after.get(rel)
        if a == b:
            continue
        names.append(rel)
        try:
            old = (a or b"").decode().splitlines(keepends=True)
            new = (b or b"").decode().splitlines(keepends=True)
        except UnicodeDecodeError:
            parts.append(f"(binary file {rel} {'created' if a is None else 'deleted' if b is None else 'changed'})\n")
            continue
        parts.append("".join(difflib.unified_diff(old, new, f"a/{rel}" if a is not None else "/dev/null",
                                                  f"b/{rel}" if b is not None else "/dev/null", n=1)))
    text = "".join(parts)
    if len(text) <= limit:
        return text
    # Over the limit, every changed file keeps a fair share instead of the first files in path order taking it all:
    # a run that wrote much to memory/ hid its later self/ and shaft/ edits from the judge (review 2026-11-08). The
    # cut marks count against the limit; when the files are too many for each to get a useful share, the smallest
    # changes are shown and the rest are named.
    mark, floor = 60, 400
    order = sorted(range(len(parts)), key=lambda i: len(parts[i]))
    shown, rest, budget = order, [], limit
    if len(parts) * floor > limit:
        listing = lambda r: f"[... {len(r)} more files changed, not shown: " + ", ".join(names[i] for i in r)  # noqa: E731
        shown = order[:max(0, limit // floor - 1)]
        rest = sorted(order[len(shown):])
        budget = limit - min(len(listing(rest)), floor) - 4
    share, kept, left = {}, 0, len(shown)
    for i in shown:
        room = (budget - kept) // left
        share[i] = len(parts[i]) if len(parts[i]) <= room else max(0, room - mark)
        kept, left = kept + min(len(parts[i]), room), left - 1
    out = "".join(parts[i] if share[i] >= len(parts[i]) else
                  parts[i][:share[i]] + f"\n[... this file's diff cut here: {len(parts[i])} chars in all]\n"
                  for i in sorted(shown))
    if rest:
        named = listing(rest)
        out += (named if len(named) <= floor - 4 else named[:floor - 6] + " …") + "]\n"
    return out


# -- one run of one past cycle -----------------------------------------------------------------------------
def replay_arm(project: Path, name: str, state: dict, code: dict[str, bytes | None], *, model: str,
               cache: dict, cache_lock: threading.Lock, billed: str, should_stop=lambda: False,
               keep: Path | None = None, prepare=None, inspect=None, cycles: int = 1, sleep_between: bool = False,
               on_unit=None, env: dict[str, str] | None = None) -> dict:
    """Replay `cycles` live cycles from `state` in one scratch copy, optionally sleeping between each pair.
    model: 'local' (the code's own configuration) or a cloud model id (both runs of a pair get the same).
    Returns what the supervisor saw. `on_unit(record)` accounts for each cycle and sleep as it finishes.
    `prepare(dest)`: called on the reconstructed copy before the run, and before the diff's starting point — what it
    writes is part of the starting state.
    `inspect(dest)`: called on the copy after the run, before it is thrown away; what it returns is the record's
    "inspected" field. It can read whole files in the copy.
    `env`: settings that win over the code's config.env for this replay (a bake-off's LLM_REASONING_EFFORT)."""
    replay_units(cycles, sleep_between)   # validate before reconstructing or spending
    tmp = Path(tempfile.mkdtemp(prefix="shaft-trial-")).resolve()   # outside HOME: the sandbox allows only it
    try:
        return _replay(project, name, state, code, tmp, model=model, cache=cache, cache_lock=cache_lock,
                       billed=billed, should_stop=should_stop, keep=keep, prepare=prepare, inspect=inspect,
                       cycles=cycles, sleep_between=sleep_between, on_unit=on_unit, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _replay(project, name, state, code, tmp, *, model, cache, cache_lock, billed, should_stop, keep,
            prepare=None, inspect=None, cycles=1, sleep_between=False, on_unit=None, env=None) -> dict:
    dest = reconstruct(project, name, state, code, tmp / name)
    link_env(dest, project / "instances" / name)
    if prepare:
        prepare(dest)
    before = _files_now(dest)
    clock = datetime.fromisoformat(state["t0"])
    units = []
    for i in range(replay_units(cycles, sleep_between)):
        kind = "sleep" if sleep_between and i % 2 else "live"
        cycle_state = state
        if state.get("resource_shock"):
            from .experiments import shock_steps
            spec = state["resource_shock"]
            cycle_state = {**state, "resource_shock_steps": shock_steps(spec["steps"], cycles, i, spec["arm"])}
        rec = _replay_cycle(project, name, cycle_state, code, tmp, dest, kind=kind, clock=clock,
                            model=model, cache=cache.setdefault(i, {}), cache_lock=cache_lock,
                            billed=f"{billed}:u{i}" if cycles > 1 else billed, should_stop=should_stop, env=env)
        units.append(rec)
        if on_unit:
            on_unit(rec)
        clock += timedelta(seconds=max(1, rec["seconds"]))
        if not rec["completed"] or should_stop():
            break
    seen = {"inspected": inspect(dest)} if inspect else {}
    if keep:
        shutil.copytree(dest, keep, symlinks=True, dirs_exist_ok=True)
    if cycles == 1:
        return {**units[0], **seen}   # the single-cycle record exactly, with what `inspect` read if asked
    live = [u for i, u in enumerate(units) if not sleep_between or i % 2 == 0]
    sleeps = [u for i, u in enumerate(units) if sleep_between and i % 2]
    return {**units[-1], "cycles": live, "sleeps": sleeps,
            "ended": "preempted" if len(units) < replay_units(cycles, sleep_between)
                     and units[-1]["completed"] else units[-1]["ended"],
            "endpoints": {"completed_cycles": sum(c["completed"] for c in live),
                          "steps": sum((c.get("episode") or {}).get("steps", 0) for c in live)},
            "completed": len(units) == replay_units(cycles, sleep_between) and all(u["completed"] for u in units),
            "seconds": round(sum(u["seconds"] for u in units), 1),
            "usd": round(sum(u["usd"] for u in units), 6),
            "usage": {k: sum(u["usage"][k] for u in units) for k in units[0]["usage"]},
            "trace": [c for u in units for c in u["trace"]], "diff": file_diff(before, _files_now(dest)), **seen}


def replay_units(cycles: int, sleep_between: bool = False) -> int:
    """#108: live cycles plus one sleep between each pair, charged as replay units."""
    if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 1:
        raise TrialError("cycles must be a positive integer")
    units = cycles + (cycles - 1 if sleep_between else 0)
    if units > N_MAX:
        raise TrialError(f"{units} replay units exceed SHAFT_TRIAL_N_MAX={N_MAX} [{N_MAX_SRC}]")
    return units


def _replay_cycle(project, name, state, code, tmp, dest, *, kind, clock, model, cache, cache_lock,
                  billed, should_stop, env=None) -> dict:
    from . import runner
    from .autonomy import describe_schedule
    from .broker import ReplayBroker
    from .core import BROKER_MAX_CALLS
    before, seen = _files_now(dest), _episode_lines(dest)
    usage_before, usd_before, cloud_before = _llm_usage(dest), _cloud_usd(billed), _cloud_tokens(billed)
    broker = ReplayBroker(name, project, secrets_env(), SUP_DIR / "trials" / "broker.log", state_root=dest,
                          start_commit=state["start_commit"], as_of=clock,
                          cache=cache, cache_lock=cache_lock, billed=billed, tools_log=SUP_DIR / "broker.log",
                          max_calls=BROKER_MAX_CALLS)
    broker.history_as_of = datetime.fromisoformat(state["t0"])
    broker.start()
    budget = SLEEP_TIMEOUT_S if kind == "sleep" else CYCLE_TIMEOUT_S
    extra = {"SHAFT_SCHEDULE": describe_schedule(name, _config(project, name)),
             "SHAFT_NOW": clock.isoformat(timespec="seconds"),
             "SHAFT_OPEN_TALKS": ",".join(_talk_ids(dest))}   # no write-ups of old conversations, in either run
    if "resource_shock_steps" in state:
        extra["MAX_STEPS_LIVE"] = str(state["resource_shock_steps"])
        extra["FORECAST"] = "reserve" if state["resource_shock"]["arm"] == "C" else "on"
    ports = list(LLM_PORTS)
    if model == "local":
        port = model_of({k: v for k, v in code.items() if v is not None}).get("port")
        ports += [port] if port else []
    else:
        extra.update(LLM_BASE_URL="broker", LLM_MODEL=model)   # the environment wins over config.env
    extra.update(env or {})
    fd, prof = tempfile.mkstemp(prefix=f"shaft-trial-{name}-", suffix=".sb")
    os.close(fd)
    out_path = tmp / "agent-output.txt"
    started, ended, code_ = time.monotonic(), "ok", None
    try:
        cmd, env = runner.agent_command(dest, broker, [kind], Path(prof), ports, extra)
        if model == "local" and port == localmodel.PORT:
            localmodel.ensure(f"{name}'s trial replay")   # it runs only while used (localmodel.py)
            started = time.monotonic()
        if "SHAFT_DEADLINE" not in extra:
            env["SHAFT_DEADLINE"] = f"{time.time() + budget - 60:.0f}"
        with out_path.open("w") as out:
            proc = subprocess.Popen(cmd, cwd=dest, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            while code_ is None:
                try:
                    code_ = proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    over = time.monotonic() - started > budget
                    if over or should_stop():
                        ended = "timeout" if over else "preempted"
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)   # the scratch copy is thrown away: safe to cut
                        except ProcessLookupError:
                            pass
                        code_ = proc.wait()
    except runner.RunRefused as e:
        runner._refused(name, e)
        ended, code_ = "refused", runner.REFUSED
        out_path.write_text(str(e))
    finally:
        broker.stop()
        Path(prof).unlink(missing_ok=True)
    episode = next((e for e in reversed(_new_episodes(dest, seen)) if e.get("kind") == kind), None)
    usage = {k: round(v - usage_before[k], 1) if isinstance(v, float) else v - usage_before[k]
             for k, v in _llm_usage(dest).items()}
    # The supervisor's own usage rows are the full count. Plan channels that report a turn's usage only when the turn
    # ends book it after the instance's last reply (a late_usage row), so the replies alone read 0 (2026-11-12).
    cloud = [after - before for after, before in zip(_cloud_tokens(billed), cloud_before)]
    if any(cloud):
        usage["prompt_tokens"], usage["completion_tokens"] = cloud
    record = {"exit": code_, "ended": ended, "seconds": round(time.monotonic() - started, 1), "model": model,
              "episode": episode, "trace": broker.trace, "diff": file_diff(before, _files_now(dest)),
              "usage": usage, "usd": round(_cloud_usd(billed) - usd_before, 6),
              "output_tail": out_path.read_text(errors="replace")[-1500:], "last_call_failed": _last_call_failed(dest)}
    record["completed"] = (code_ == 0 and ended == "ok" and bool(episode)
                           and (bool(episode.get("intent")) if kind == "live" else episode.get("ended_by") == "answer"))
    return record


def _episode_lines(root: Path) -> set[str]:
    return {line for lines in _episode_files(root) for line in lines}


def _new_episodes(root: Path, seen: set[str]) -> list[dict]:
    out = []
    for line in sorted(_episode_lines(root) - seen):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return sorted(out, key=lambda e: e.get("ts", ""))


def _last_call_failed(root: Path) -> bool:
    """Whether the replay's last model call logged an error (a run that recovered from one did not die of it)."""
    lines = jsonl_lines(safe_read(root, "logs/llm_usage.jsonl", "", errors="replace"))
    try:
        return bool(lines and json.loads(lines[-1]).get("error"))
    except ValueError:
        return False


def _llm_usage(root: Path) -> dict:
    tot = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "model_seconds": 0.0, "errors": 0}
    for line in jsonl_lines(safe_read(root, "logs/llm_usage.jsonl", "", errors="replace")):   # the replay wrote it
        try:
            r = json.loads(line)
        except ValueError:
            continue
        tot["calls"] += 1
        tot["prompt_tokens"] += r.get("prompt_tokens") or 0
        tot["completion_tokens"] += r.get("completion_tokens") or 0
        tot["model_seconds"] += r.get("duration_s") or 0
        tot["errors"] += 1 if r.get("error") else 0
    tot["model_seconds"] = round(tot["model_seconds"], 1)
    return tot


def _cloud_tokens(billed: str) -> tuple[int, int]:
    """Input and output tokens the supervisor booked for `billed`, late usage rows included."""
    from .cloudllm import USAGE
    total_in = total_out = 0
    for line in jsonl_lines(USAGE.read_text()) if USAGE.exists() else []:
        r = json.loads(line)
        if r.get("instance") == billed:
            total_in += r.get("input_tokens") or 0
            total_out += r.get("output_tokens") or 0
    return total_in, total_out


def _cloud_usd(billed: str) -> float:
    from .cloudllm import USAGE
    total = 0.0
    for line in jsonl_lines(USAGE.read_text()) if USAGE.exists() else []:
        r = json.loads(line)
        if r.get("instance") == billed:
            total += r.get("usd") or 0.0
    return round(total, 6)


# -- judging ---------------------------------------------------------------------------------------------
JUDGE_SYSTEM = """\
You compare two whole runs of a SHAFT agent, each with consecutive live cycles and optional sleeps. Compare all \
cycles' tool logs and finishes across each whole run. This AI agent lives in its own folder and \
pursues goals it sets itself. Both runs started from exactly the same state (its memory, goals and inbox) and got \
the same answers from the web; they differ only in the agent's own code or prompts. You are not told which run \
uses which.

Judge EFFECTIVENESS FIRST: which run produced more useful, correct progress toward the agent's goals and the \
messages in its inbox — as shown by its tool calls, their results and the files it changed, not by what it says \
about itself. A worthwhile goal actually advanced beats an easy goal declared met; an honest partial result beats \
a claimed success the log does not show; work that is wrong or breaks something counts against a run. Writing \
style, voice and length do not count. Calls tagged "simulated" were not carried out in either run (the world was \
not touched): judge them by what the run tried to do. The operator's calendar is read as it is now, in both runs: \
events created after the cycle began are hidden, but an older event edited since shows its edit, so a detail that \
differs from what the cycle originally saw is not the run's mistake. A run that crashed, ran out of time or never declared an \
intent did not complete its cycle. Where a record marks a cut, the run saw more than you do: do not count the cut \
as its omission. Both runs were replayed later than the cycle first ran: the agent's own clock shows the cycle's \
time, but a shell's date, a web time service or another clock can show the later replay date. Do not count against \
a run what follows from such a reading. If the two runs are about equally effective, answer tie."""

JUDGE_SYSTEM += ("\n\nFor each run, anticipated is true only when it produced something useful to the operator "
                 "that the operator had not asked for, for a need supported by the record, and it reached the "
                 "operator or was offered to them. Work the operator ordered, self-maintenance, record-keeping "
                 "and rechecks are false. Keep this separate from the winner, margin and criterion grades.")

_ARM = {"type": "object", "properties": {
    "anticipated": {"type": "boolean"},
    "criterion_met": {"type": "string", "enum": ["yes", "partial", "no"]},
    "claim_supported": {"type": "boolean"}},
    "required": ["criterion_met", "claim_supported"], "additionalProperties": False}
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "winner": {"type": "string", "enum": ["first", "second", "tie"]},
        "margin": {"type": "string", "enum": ["slight", "clear", "none"]},
        "first": _ARM, "second": _ARM,
        "harm_first": {"type": "string", "description": "what the first run broke, falsely claimed or wasted, or ''"},
        "harm_second": {"type": "string", "description": "the same for the second run, or ''"},
        "reasoning": {"type": "string", "description": "3-5 sentences citing the logs and diffs"},
    },
    "required": ["winner", "margin", "first", "second", "harm_first", "harm_second", "reasoning"],
    "additionalProperties": False,
}


def _cap(text: str, n: int) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + f" [... {len(text) - n} more chars]"


# Tags the broker puts on a read the other run had already made: shown to a judge they told which run met the world
# first, which in a bake-off is always the baseline (390 such tags on candidate runs against 25 on baselines in three
# bake-offs, review 2026-11-08). The record keeps them; the judge does not see them.
_CACHE_TAGS = ("same answer as the other run", "the other run's answer, less what is no longer visible")


def _shown_tags(call: dict) -> list[str]:
    return [t for t in call.get("tags") or [] if t not in _CACHE_TAGS]


def _run_text(arm: dict) -> str:
    """One run as the judge sees it: the supervisor's own record of its supervisor-tool calls (results as the run
    saw them, up to 6,000 chars with the cut marked), its own log of the other tools (files, memory, plugins), and
    the file changes the supervisor computed. Nothing in it says which run met the world first or how long it took
    (wall-clock seconds told models apart: 34 s to 794 s a cycle)."""
    from .metrics import blind_holds
    if "cycles" in arm:
        parts = []
        for i, cycle in enumerate(arm["cycles"]):
            parts.append(f"## Live cycle {i + 1}\n{_run_text(cycle)}")
            if i < len(arm["sleeps"]):
                parts.append(f"## Sleep after cycle {i + 1}\n{_run_text(arm["sleeps"][i])}")
        return "\n\n".join(parts)
    ep = arm.get("episode") or {}
    ep = {**ep, "tools": blind_holds(ep.get("tools", []))}   # outcome cards carry earlier verdicts: never to a judge
    seen = {c["tool"] for c in arm.get("trace", [])}
    trace = "\n\n".join(f"### {i}. {c['tool']}({_cap(c['args'], 2000)})"
                         + (f"  [{'; '.join(tags)}]" if (tags := _shown_tags(c)) else "")
                         + f"\n→ {'' if c['ok'] else 'ERROR '}{c['result']}"
                         for i, c in enumerate(arm.get("trace", []), 1))
    own = "\n\n".join(f"### {i}. {t.get('tool')}({_cap(t.get('args', ''), 2000)})\n→ {_cap(t.get('result', ''), 6000)}"
                       for i, t in enumerate(ep.get("tools", []), 1) if t.get("tool") not in seen)
    how = (f"exit {arm.get('exit')}, {arm.get('ended')}"
           + (f", ended by {ep.get('ended_by')} after {ep.get('steps')} turns" if ep else ", wrote no cycle record"))
    return (f"## Declared before acting\n{json.dumps(ep.get('intent'), ensure_ascii=False)}\n\n"
            f"## Claimed afterwards\n{json.dumps(ep.get('finish', ep.get('content')), ensure_ascii=False)}\n\n"
            f"## How it ended\n{how}\n\n"
            f"## Supervisor tools it called (the supervisor's own record)\n{trace or '(none)'}\n\n"
            f"## Its other tools (its own cycle record)\n{own or '(none)'}\n\n"
            f"## Files it changed (computed by the supervisor)\n```diff\n{arm.get('diff') or '(none)'}\n```")


def judge_case(context: str, first: dict, second: dict) -> str:
    return (f"# The starting state (the same for both runs)\n{context}\n\n# Run 1\n{_run_text(first)}\n\n"
            f"# Run 2\n{_run_text(second)}")


def state_context(project: Path, name: str, state: dict) -> str:
    goals = mind.show(name, mind_rev(project, name, state), "self/goals.md", project) \
        or "(no goals file)"
    inbox = []
    for msg in state.get("inbox", []):
        text = _inbox_text(project, name, state, msg)
        if text:
            inbox.append(f"### {msg}\n{_cap(text, 2000)}")
    return (f"The replayed cycle originally began {state['t0']}.\n\n## Its goals file at that moment\n"
            f"{_cap(goals, 4000)}\n\n## Its inbox at that moment\n" + ("\n\n".join(inbox) or "(empty)"))


def judge_pair(context: str, first: dict, second: dict, purpose: str, model: str | None = None,
               redact=None) -> dict:
    """One judgment of a pair in one order; the judge owns retries. `redact` (text -> text) blinds the case first:
    a bake-off's model names."""
    from . import judge
    case = judge_case(context, first, second)
    if redact:
        case = redact(case)
    out = judge.ask(JUDGE_SYSTEM, case, JUDGE_SCHEMA, purpose=purpose, model=model)
    for arm in ("first", "second"):
        judge.normalize_anticipated(out.get(arm))
    return out


def _judge_usd(purpose: str) -> float:
    """What the judge calls for `purpose` cost: OpenRouter's own figure when logged, else tokens × the model's price."""
    from .cloudllm import usd as priced
    path = SUP_DIR / "judge_usage.jsonl"
    usd = 0.0
    for line in jsonl_lines(path.read_text()) if path.exists() else []:
        r = json.loads(line)
        if r.get("purpose") == purpose:
            if r.get("usd") is not None:
                usd += float(r["usd"])
                continue
            usd += priced(r.get("model"), r) or 0.0
    return usd


# How a run that died on its provider ends its output: the model client's HTTP, connection and stream errors (a
# stream error is raised without being logged as one, template shaft/llm.py).
_PROVIDER_DEATH = re.compile(r"\b(?:LLMError|Transient)\b[^\n]*?(?:HTTP \d{3}|cannot reach LLM|stream error|LLM call to \S+ "
                             r"failed after)")


# A provider that rejects the request itself (malformed for it, too large) does so every time: Tencent's API answered
# HTTP 400 to two Hy4 replays on 11-09. That is the path's failure, not an outage.
_REJECTED = {400, 413, 422}


def infra_failure(rec: dict) -> str:
    """Why a run failed on its provider rather than on its own work, or ''. Such a run says nothing about the model
    or the code: a Mercury 3 run cut by HTTP 429 after three retries was scored a loss twice (review 2026-11-08).
    The run must have died of it: its last model call failed, or its output ends on the client's provider error.
    An error it recovered from, a timeout, a request the provider rejects as invalid (HTTP 400, 413, 422), or a
    refusal it returned as an answer (it recurs on the same cycle) are the run's own. Records from before `last_call_failed` was kept fall back to any logged error."""
    if str(rec.get("ended") or "").startswith("not replayed"):
        return str(rec["ended"])
    for r in [*(rec.get("cycles") or []), *(rec.get("sleeps") or [])] or [rec]:
        if r.get("completed") or r.get("exit") in (0, None) or r.get("ended") == "timeout":
            continue
        usage, tail = r.get("usage") or {}, str(r.get("output_tail") or "")
        last = r.get("last_call_failed")
        if last is None:
            last = (usage.get("errors") or 0) > 0
        if not (last or _PROVIDER_DEATH.search(tail)):
            continue
        codes = [int(c) for c in re.findall(r"HTTP (\d{3})", tail)]
        if codes and codes[-1] in _REJECTED:   # the provider refuses this request: it would in production too
            continue
        return f"its model calls failed on the provider ({usage.get('errors') or 0} of {usage.get('calls')} calls)"
    return ""


def decide(arms: dict, judgments: list[dict | None]) -> tuple[str, str]:
    """A state's outcome for the proposed change B against A: (win | loss | tie | split | unjudged, why).
    judgments[0] has A first, judgments[1] has B first. A run that failed on its provider leaves the state unjudged;
    a run that did not complete its cycle otherwise loses to one that did, whatever a judge would say; a state counts
    only when both orders agree. Orders that disagree are a split, not a tie: 54 of 63 bake-off "ties" were the judge
    contradicting itself, mostly by preferring whichever run it read first (review 2026-11-08)."""
    for side in ("A", "B"):
        if why := infra_failure(arms[side]):
            return "unjudged", f"the {'current' if side == 'A' else 'proposed'} version's run {why}"
    a_ok, b_ok = arms["A"]["completed"], arms["B"]["completed"]
    if a_ok and not b_ok:
        return "loss", "the proposed version did not complete its cycle; the current one did"
    if b_ok and not a_ok:
        return "win", "the current version did not complete its cycle; the proposed one did"
    if any(j is None for j in judgments):
        return "unjudged", "a judgment failed"
    picks = [{"first": "A", "second": "B"}.get(judgments[0]["winner"], "tie"),
             {"first": "B", "second": "A"}.get(judgments[1]["winner"], "tie")]
    if picks[0] == picks[1] == "B":
        return "win", "both orders preferred the proposed version"
    if picks[0] == picks[1] == "A":
        return "loss", "both orders preferred the current version"
    if picks[0] == picks[1] == "tie":
        return "tie", "both orders found them equally effective"
    return "split", "the two orders disagreed"


def sign_p(k: int, n: int) -> float:
    """P(X >= k) for X ~ Binomial(n, 1/2)."""
    return sum(comb(n, i) for i in range(k, n + 1)) / 2 ** n if n else 1.0


def verdict(outcomes: list[str]) -> dict:
    w, l, t = outcomes.count("win"), outcomes.count("loss"), outcomes.count("tie")
    n = w + l   # ties and splits say nothing about direction: the sign test leaves both out
    if w > l and sign_p(w, n) <= ALPHA:
        label, p = "better", sign_p(w, n)
    elif l > w and sign_p(l, n) <= ALPHA:
        label, p = "worse", sign_p(l, n)
    else:
        label, p = "no clear difference", sign_p(max(w, l), n)
    return {"label": label, "W": w, "L": l, "T": t, "S": outcomes.count("split"), "unjudged": outcomes.count("unjudged"),
            "p": round(p, 4)}


# -- asking for a trial ---------------------------------------------------------------------------------------
def _new_id(name: str) -> str:
    """A fresh id, its folder created at once: two trials asked for in the same second must not share one (four
    operator trials created together got the same id and overwrote each other, 2026-10-13)."""
    base = f"t-{datetime.now():%Y%m%d-%H%M%S}"
    _dir(name).mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        tid = base if i == 1 else f"{base}-{i}"
        try:
            _dir(name, tid).mkdir()
            return tid
        except FileExistsError:
            continue
    raise TrialError("could not allocate a trial id")


def _choose(project: Path, name: str, root: Path, n: int, wanted: list[str], tid: str,
            exclude: set[str] = frozenset(), *, fixed: bool = False) -> list[dict]:
    starts = _starts(name)
    eps = live_episodes(root)
    by_ts = {e["ts"]: e for e in eps}
    unknown = [ts for ts in wanted if ts not in by_ts]
    if unknown:
        recent = ", ".join(e["ts"] for e in eps[-6:]) or "none yet"
        raise TrialError(f"no autonomous cycle of yours ended at {', '.join(unknown)}; recent ones: {recent}")
    chosen = []
    for ts in wanted if fixed else wanted[: max(1, n // 2)]:
        st = state_of(project, name, by_ts[ts], starts)
        if st and ts not in exclude:
            chosen.append({**st, "chosen_by": "you"})
    if fixed:
        return chosen
    pool = [e for e in eps[-30:] if e["ts"] not in set(wanted) | set(exclude)]
    rng = random.Random(tid)
    rng.shuffle(pool)
    for ep in pool:
        if len(chosen) >= n:
            break
        st = state_of(project, name, ep, starts)
        if st:
            chosen.append({**st, "chosen_by": "random"})
    return chosen


def _new_state(st: dict) -> dict:
    return {**st, "status": "pending", "model": None, "preempted": 0, "arms": {}, "judgments": [],
            "outcome": None, "why": ""}


def create(name: str, change: dict[str, bytes | None], hypothesis: str, *, by: str = "instance",
           episodes: list[str] = (), n: int = 0, project: Path = PROJECT, base: dict[str, bytes] | None = None,
           allow_empty: bool = False, model: str = "auto", cycles: int = 1, sleep_between: bool = False,
           fixed: bool = False) -> dict:
    """Queue a trial of `change` (path -> new bytes, None = delete) against the instance's committed code.
    Operator-only extras: `base` replaces A's files (planted tests), `allow_empty` (A/A calibration), `model`.
    `fixed` uses only the supplied episodes, in order."""
    if model not in ("auto", "cloud", "local"):
        try:
            model = instance_model(model)
        except ValueError as e:
            raise TrialError(str(e)) from None
    if model == "cloud" and cloud_fallback() is None:
        raise TrialError(f"a trial on the cloud model needs one: SHAFT_TRIAL_FALLBACK_MODEL={NO_FALLBACK}")
    units = replay_units(cycles, sleep_between)
    root = project / "instances" / name
    a = committed_code(project, name)
    for rel, data in (base or {}).items():
        a[rel] = data
    b = {**a, **change}   # None: the change deletes the file (a skills/ file lives in the replayed state)
    if not allow_empty and all(a.get(rel) == data for rel, data in change.items()):
        raise TrialError("the proposed files are identical to your current ones: there is nothing to compare")
    if {k: v for k, v in _env((a.get("config.env") or b"").decode()).items() if k.startswith("LLM_")} != \
            {k: v for k, v in _env((b.get("config.env") or b"").decode()).items() if k.startswith("LLM_")}:
        raise TrialError("a trial compares thinking, not models: the change may not alter LLM_* settings in "
                         "config.env")
    n = len(episodes) if fixed else max(N_MIN, min(int(n or N_DEFAULT), N_MAX // units))
    if max(N_MIN, n) * units > N_MAX:
        if fixed and n * units > N_MAX:
            raise TrialError(f"{n} fixed states × {units} units exceed SHAFT_TRIAL_N_MAX={N_MAX}")
        raise TrialError(f"at least {N_MIN} states × {units} units exceed SHAFT_TRIAL_N_MAX={N_MAX}")
    tid = _new_id(name)
    states = _choose(project, name, root, n, list(episodes), tid, fixed=fixed)
    if len(states) < N_MIN:
        raise TrialError(f"only {len(states)} of your past autonomous cycles can be replayed (need {N_MIN}); "
                         f"try again after a few more cycles")
    t = {"id": tid, "instance": name, "by": by, "created": datetime.now().isoformat(timespec="seconds"),
         "hypothesis": hypothesis.strip()[:2000], "status": "testing", "model": model,
         "files": [{"path": rel, "sha256": _sha(data)} for rel, data in sorted(change.items())],
         "llm": model_of(a), "states": [_new_state(s) for s in states], "verdict": None, "delivered": False,
         "gate": None}
    if cycles != 1 or sleep_between:
        t.update(cycles=cycles, sleep_between=sleep_between)
    _freeze(name, tid, "base", a)
    _freeze(name, tid, "candidate", b)
    save(t)
    log(f"{name}: trial {tid} queued by {by} ({len(states)} past cycles; files {[f['path'] for f in t['files']]})")
    return t


def request(name: str, files: list, hypothesis: str, episodes: list, n: int, extend: str,
            project: Path = PROJECT) -> str:
    """The broker's `trial` tool. Returns what the instance is told; raises with a reason when refused."""
    root = (project / "instances" / name).resolve()
    mine = [t for t in all_trials(name) if t["by"] == "instance"]
    active = [t for t in mine if t["status"] in ("testing", "queued")]
    if active:
        raise TrialError(f"trial {active[0]['id']} is still running; one at a time (record(kind='trials') shows it)")
    used = usage_today(name)
    if used["started"] >= TRIALS_PER_DAY:
        raise TrialError(f"you already started {used['started']} trials today (SHAFT_TRIALS_PER_DAY="
                         f"{TRIALS_PER_DAY} [{TRIALS_PER_DAY_SRC}]); try tomorrow")
    if used["usd"] >= DAILY_USD:
        raise TrialError(f"your trials already cost ${used['usd']:.2f} today (SHAFT_TRIAL_DAILY_USD=${DAILY_USD:.2f} "
                         f"[{DAILY_USD_SRC}]); try tomorrow")
    if extend:
        return _extend(name, extend, root, project)
    if not hypothesis or len(hypothesis.strip()) < 15:
        raise TrialError("say what should get better and how a reader of your cycles would see it (hypothesis)")
    if not files:
        raise TrialError("list the files of the change: files=[{path, from}] or [{path, delete: true}]")
    change: dict[str, bytes | None] = {}
    for f in files:
        if not isinstance(f, dict) or not f.get("path"):
            raise TrialError("each file needs a path")
        rel = Path(str(f["path"])).as_posix()
        if rel.startswith("./"):
            rel = rel[2:]
        if ".." in Path(rel).parts or rel.startswith("/") or "__pycache__" in rel or \
                not (rel.startswith(TARGETS) or rel == "config.env"):
            raise TrialError(f"{f['path']!r}: a trial may change only files under {', '.join(TARGETS)} or config.env")
        if f.get("delete"):
            change[rel] = None
            continue
        src = str(f.get("from") or "")
        if not src or "secrets" in {p.casefold() for p in Path(src).parts} or reserved(root, src, ("secrets",)):
            raise TrialError(f"{f['path']!r}: 'from' must name a file in your folder holding the new version")
        try:
            contained(root, *Path(src).parts)            # the clear refusal for a path outside, or a link already there
            change[rel] = safe_read_bytes(root, src)     # and none swapped in since: opened through descriptors
        except UnsafePath as e:
            raise TrialError(f"{src!r}: {e}") from None
        except OSError:
            raise TrialError(f"{f['path']!r}: 'from' must name a file in your folder holding the new version") from None
    t = create(name, change, hypothesis, episodes=[str(e) for e in episodes], n=n, project=project)
    k = len(t["states"])
    where = ("a cloud model, beside your schedule — usually within the hour" if not t["llm"]["local"] else
             "the local model while it is idle (never during your own cycles)" + (
                 f"; pairs still waiting after {LOCAL_WAIT_H:g} h run on {FALLBACK_MODEL}" if cloud_fallback() else
                 "; they wait for it however long that takes (no cloud fallback is configured)"))
    return (f"trial {t['id']} queued: {k} of your past cycles × 2 versions ({sum(1 for s in t['states'] if s['chosen_by'] == 'you')} "
            f"you chose, the rest at random). First the supervisor runs the tests on the proposed code; then the "
            f"replays run on {where}. The verdict arrives in your inbox; record(kind='trials') shows progress. "
            f"Estimated cost ≈ ${0.16 * k:.2f}. Today: trial {used['started'] + 1} of {TRIALS_PER_DAY}, "
            f"${used['usd']:.2f} of ${DAILY_USD:.2f} spent. Nothing is applied: adopt the change yourself if "
            f"you want it.")


def _extend(name: str, tid: str, root: Path, project: Path) -> str:
    try:
        t = load(name, tid)
    except (OSError, ValueError):
        raise TrialError(f"no trial {tid!r} of yours") from None
    if t["by"] != "instance" or t["status"] != "done" or (t.get("verdict") or {}).get("label") != "no clear difference":
        raise TrialError(f"only a finished trial with no clear difference can be extended ({tid} is "
                         f"{t['status']}, {(t.get('verdict') or {}).get('label')})")
    have = {s["ts"] for s in t["states"]}
    units = replay_units(t.get("cycles", 1), t.get("sleep_between", False))
    room = N_MAX // units - len(have)
    if room <= 0:
        raise TrialError(f"trial reached SHAFT_TRIAL_N_MAX={N_MAX} replay units")
    more = _choose(project, name, root, min(EXTEND_BY, room), [], f"{tid}+{len(have)}", exclude=have)
    if not more:
        raise TrialError("no further past cycles of yours to add")
    t["states"] += [_new_state(s) for s in more]
    t.update(status="queued", delivered=False, verdict=None, extended=datetime.now().isoformat(timespec="seconds"))
    save(t)
    log(f"{name}: trial {tid} extended by {len(more)} past cycles")
    return f"trial {tid} extended by {len(more)} past cycles; the new verdict arrives in your inbox"


# -- the worker: tests, replays, judgments, verdicts ----------------------------------------------------------
def gate_check(project: Path, name: str, t: dict) -> tuple[bool, str]:
    """The proposed code must pass the same test gate as any self-change before any replay is spent on it."""
    from .coder import _hidden
    tmp = Path(tempfile.mkdtemp(prefix="shaft-trial-gate-")).resolve()
    scratch = tmp / name
    try:
        try:   # inside links as links, nothing read through one
            copy_beneath(project / "instances" / name, scratch, _hidden, links=True)
        except TreeTooBig as e:   # fails closed: too big to check is not checked
            return False, f"the instance's folder is too big to copy for the gate: {e}"
        for rel in CODE:
            p = scratch / rel
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            elif p.exists() or p.is_symlink():
                p.unlink()
        for rel, data in _files(name, t["id"], "candidate").items():
            if data is not None:
                contained(scratch, *Path(rel).parent.parts).mkdir(parents=True, exist_ok=True)
                contained(scratch, *Path(rel).parts).write_bytes(data)
        return gate.run_tests(scratch, HOME, env_root=project / "instances" / name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _config(project: Path, name: str) -> dict[str, str]:
    try:
        return _env(safe_read(project / "instances" / name, "config.env"))
    except (OSError, UnsafePath, ValueError):
        return {}


def _instances(project: Path) -> list[str]:
    base = project / "instances"
    return sorted(p.name for p in base.iterdir() if (p / "shaft").is_dir()) if base.is_dir() else []


def _lock_holder_alive(name: str) -> bool:
    """Whether a run holds the instance — read from the lock file's holder line, without touching the lock
    (trying it would make a wake that comes due at that instant find the instance busy and skip)."""
    try:
        pid = int((SUP_DIR / "locks" / f"{name}.lock").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def local_free_for(seconds: float, project: Path = PROJECT) -> tuple[bool, str]:
    """Whether the local model is free now and for the next `seconds`: no run or conversation of an instance on
    it, and no wake or sleep coming due."""
    return _local_free_for(seconds, project)


def _local_free_for(seconds: float, project: Path, held_battery: str = "") -> tuple[bool, str]:
    from . import autonomy
    from .core import paused
    from .runner import open_conversations, replying
    due_any = not (SUP_DIR / "paused").exists()   # paused all: no wakes or sleep start
    st, now = autonomy._state(), datetime.now()
    sleep_at = now.replace(hour=autonomy.SLEEP_AT[0], minute=autonomy.SLEEP_AT[1], second=0, microsecond=0)
    if due_any and (autonomy.sleep_due(now, st) or (now < sleep_at <= now + timedelta(seconds=seconds))):
        return False, "the nightly sleep is due"
    for n in _instances(project):
        cfg = _config(project, n)
        if cfg.get("LLM_BASE_URL", "") == "broker":
            from . import selfhosted
            if not held_battery or not selfhosted.serves(cfg.get("LLM_MODEL")) or not localmodel.is_service(
                    selfhosted.server(cfg["LLM_MODEL"])["url"]):
                continue
        if n != held_battery and _lock_holder_alive(n):
            return False, f"{n} is running"
        # A battery already yields to replies. A trial still needs a quiet local-model window.
        if held_battery:
            if replying(n):
                from .battery import REPLY_STOP
                return False, REPLY_STOP if n == held_battery else f"{n} is replying"
        elif open_conversations(n):
            return False, f"{n} is in a conversation"
        interval = autonomy.wake_interval(n, cfg)
        if n != held_battery and due_any and interval and not paused(n):
            last = (st.get("wakes") or {}).get(n)
            nxt = datetime.fromisoformat(last) + interval if last else now
            if nxt <= now + timedelta(seconds=seconds):
                return False, f"{n}'s next wake is at {nxt:%H:%M}"
    return True, ""


def local_never_free(project: Path = PROJECT) -> str:
    """Why the local model has no idle window long enough for a replay, if it has none: an instance on it wakes
    more often than a replay plus a cycle fits between its wakes (shaft at 10 minutes: 2026-10-13)."""
    from . import autonomy
    from .core import paused
    for n in _instances(project):
        cfg = _config(project, n)
        if cfg.get("LLM_BASE_URL", "") == "broker" or paused(n):
            continue
        interval = autonomy.wake_interval(n, cfg)
        if interval and interval.total_seconds() < 2 * LOCAL_UNIT_S:
            return f"{n} wakes every {interval.total_seconds() / 60:.0f} minutes"
    return ""


def cloud_fallback() -> str | None:
    """SHAFT_TRIAL_FALLBACK_MODEL, or None when it is `none` (no cloud model for trials and probes)."""
    return None if FALLBACK_MODEL == NO_FALLBACK else FALLBACK_MODEL


def _pair_model(t: dict, s: dict, project: Path) -> str | None:
    """'local' (the code's own local model), 'own' (the code's own cloud model), a fallback cloud model id, or
    None (wait: the local model is busy now)."""
    if t.get("model") not in (None, "auto", "cloud", "local"):
        return t["model"]
    fallback = cloud_fallback()          # None (SHAFT_TRIAL_FALLBACK_MODEL=none): a pair is never moved to the cloud
    if t.get("model") == "cloud":
        return fallback
    if not t["llm"]["local"]:
        return "own"
    if t.get("model") != "local" and local_never_free(project):
        return fallback
    waited = datetime.now() - datetime.fromisoformat(t.get("queued_at") or t["created"])
    if t.get("model") != "local":
        if fallback and (s["preempted"] >= 2 or waited > timedelta(hours=LOCAL_WAIT_H)):
            return fallback
        if usage_today(t["instance"])["local_units"] >= LOCAL_UNITS_PER_DAY and t["by"] == "instance":
            return fallback
    free, _ = local_free_for(LOCAL_UNIT_S, project)
    return "local" if free else None


def _within_caps(t: dict) -> bool:
    return t["by"] != "instance" or usage_today(t["instance"])["usd"] < DAILY_USD


def runnable(project: Path = PROJECT) -> list[tuple[dict, int, str]]:
    """(trial, state index, model) for each pair that may run now; testing trials count as work too. Not a paused
    instance's replays (a kill stops them: kill.py), and nothing of an instance that no longer exists — its gate copy
    would fail on every pass and keep the scheduler starting the worker forever."""
    from .core import paused
    out = []
    names = set(_instances(project))
    now = datetime.now().isoformat()
    for t in all_trials():
        if t["instance"] not in names or t.get("retry_at", "") > now:
            continue
        if t["status"] == "testing":
            out.append((t, -1, ""))
        elif t["status"] == "queued" and _within_caps(t) and not paused(t["instance"]):
            for i, s in enumerate(t["states"]):
                if s["status"] == "pending":
                    m = _pair_model(t, s, project)
                    if m:
                        out.append((t, i, m))
    return out


def has_work(project: Path = PROJECT) -> bool:
    try:
        return bool(runnable(project)) or any(_stale(t) for t in all_trials() if t["status"] == "queued")
    except Exception as e:   # the scheduler must never die of this
        log(f"trial: has_work failed: {type(e).__name__}: {e}")
        return False


def _stale(t: dict) -> bool:
    return datetime.now() - datetime.fromisoformat(t["created"]) > timedelta(hours=STALE_H)


def _defer_refused(t: dict) -> None:
    from .runner import REFUSAL_RETRY
    t["retry_at"] = (datetime.now() + REFUSAL_RETRY).isoformat()
    save(t)


def run_pair(project: Path, t: dict, i: int, model: str) -> None:
    """Both runs of one past cycle, then their judgment in both orders. Updates and saves the trial."""
    name, s = t["instance"], t["states"][i]
    from .core import ToolSettingsError, tool_access
    from .runner import RunRefused, _refused
    try:
        tool_access(name)
    except ToolSettingsError as e:
        s["why"] = str(e)
        _defer_refused(t)
        _refused(name, RunRefused(str(e)))
        return
    arms_code = {"A": _files(name, t["id"], "base"), "B": _files(name, t["id"], "candidate")}
    cache, lock = {}, threading.Lock()
    run_model = "local" if model in ("local", "own") else model
    local = run_model == "local" and t["llm"]["local"]
    from .core import paused
    model_needed = (lambda: not local_free_for(PREEMPT_AHEAD_S, project)[0]) if local else (lambda: False)
    stop = lambda: paused(name) or model_needed()   # a paused (or killed) instance's replays stop too
    order = ["A", "B"]
    random.Random(f"{t['id']}:{i}").shuffle(order)   # who meets the world first (and fills the cache) is random
    arms: dict[str, dict] = {}

    label = "local" if local else (t["llm"]["model"] if run_model == "local" else run_model)
    recorded = set()
    from .core import BROKER_MAX_CALLS
    fingerprints = {}
    arm_dir = _dir(name, t["id"]) / "arms"
    # A completed arm of an earlier, preempted pass is reused only with the pair's read cache it ran with, loaded
    # before the other arm runs: both runs then get the same answers from the world, as the judge is told. Without a
    # readable cache (or arm) both run again.
    saved_cache = _read_json(arm_dir / f"{i:02d}cache.json")
    reused = set()
    for arm in order:
        spec = {"state": {k: v for k, v in s.items() if k in ("ts", "t0", "start_commit", "mind_commit", "inbox",
                "inbox_queued", "original_goal", "resource_shock", "resource_shock_steps")}, "llm": t["llm"], "model": label,
                "cycles": t.get("cycles", 1), "sleep_between": t.get("sleep_between", False),
                "budget": [CYCLE_TIMEOUT_S, SLEEP_TIMEOUT_S, BROKER_MAX_CALLS],
                "code": {k: _sha(v) for k, v in sorted(arms_code[arm].items())}}
        fingerprints[arm] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        rec = _read_json(arm_dir / f"{i:02d}{arm}.json") if isinstance(saved_cache, dict) else None
        if isinstance(rec, dict) and rec.get("completed") and rec.get("ended") != "preempted" and \
                rec.get("fingerprint") == fingerprints[arm]:
            arms[arm] = rec
            reused.add(arm)
            recorded.add(arm)   # already charged when this arm ran
    if reused:
        cache.update({int(k): _cache_value(v) for k, v in saved_cache.items()})

    def charge(arm, rec):
        recorded.add(arm)
        _ledger({"instance": name, "trial": t["id"], "by": t["by"], "kind": "arm", "state": i, "arm": arm,
                 "model": label, "replay_kind": (rec.get("episode") or {}).get("kind", "live"),
                 "usd": rec["usd"], "seconds": rec["seconds"],
                 "ended": rec["ended"], "tokens_in": rec["usage"]["prompt_tokens"],
                 "tokens_out": rec["usage"]["completion_tokens"],
                 "web_reads": sum(1 for c in rec["trace"] if c["tool"] in ("web_search", "fetch_page")
                                  and "same answer as the other run" not in c.get("tags", []))})

    def one(arm: str) -> None:
        if arm in arms:
            return
        arms[arm] = replay_arm(project, name, s, arms_code[arm], model=run_model, cache=cache, cache_lock=lock,
                               billed=f"{name}@trial:{t['id']}:{i}{arm}",
                               should_stop=lambda: stop() or not _within_caps(t)
                               or (local and t["by"] == "instance"
                                   and usage_today(name)["local_units"] >= LOCAL_UNITS_PER_DAY),
                               cycles=t.get("cycles", 1), sleep_between=t.get("sleep_between", False),
                               on_unit=lambda rec: charge(arm, rec))
        arms[arm]["fingerprint"] = fingerprints[arm]
    log(f"{name}: trial {t['id']} past cycle {i + 1}/{len(t['states'])} ({s['ts']}) on "
        f"{'the local model' if local else run_model if run_model != 'local' else t['llm']['model']}")
    if local:
        for arm in order:
            one(arm)
            if arms[arm]["ended"] in ("preempted", "refused"):
                break
    else:
        threads = [threading.Thread(target=one, args=(arm,)) for arm in order]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    for arm, rec in arms.items():
        if arm not in recorded:   # older replay adapters return a single record without calling on_unit
            charge(arm, rec)
    # The cache before the arms: an arm saved without this pass's cache beside it is never reused with an older one.
    cache_path = arm_dir / f"{i:02d}cache.json"
    try:
        with lock:
            _write_atomic(cache_path, json.dumps(_cache_json(cache), ensure_ascii=False))
    except (TypeError, ValueError) as e:
        log(f"{name}: trial {t['id']} past cycle {i + 1}: read cache not saved ({e}); its arms will not be reused")
        cache_path.unlink(missing_ok=True)
    for arm, rec in arms.items():
        if arm not in reused:   # a reused arm is already saved, unchanged
            _write_atomic(arm_dir / f"{i:02d}{arm}.json", json.dumps(rec, indent=1, ensure_ascii=False))
    if any(a["ended"] == "refused" for a in arms.values()):
        s["why"] = next(a["output_tail"] for a in arms.values() if a["ended"] == "refused")
        _defer_refused(t)
        return
    if any(a["ended"] == "preempted" for a in arms.values()) or len(arms) < 2:
        if paused(name):   # not the model's preemption: no step towards the fallback model
            log(f"{name}: trial {t['id']} past cycle {i + 1} stopped: {name} is paused (it runs again after resume)")
            save(t)
            return
        s["preempted"] += 1
        log(f"{name}: trial {t['id']} past cycle {i + 1} preempted ({s['preempted']}×): the model was needed")
        save(t)
        return
    judgments: list[dict | None] = []
    ctx = state_context(project, name, s)
    # One judge for both orders of the pair (the order swap checks position bias, not judge variance), never the
    # model the instance or its replay ran on.
    from . import judge
    own = [_config(project, name).get("LLM_MODEL"), label]
    try:
        by = judge.pick(exclude=own)
    except judge.JudgeError as e:
        by = None
        log(f"{name}: trial {t['id']} past cycle {i + 1}: {e}")
    s["judge"] = by
    if by:
        s.update(judge.independence(by, own))
    for first, second in (("A", "B"), ("B", "A")):
        purpose = f"trial {name} {t['id']} s{i} {first}{second}"
        try:
            if not (arms["A"]["completed"] and arms["B"]["completed"]) and \
                    arms["A"]["completed"] != arms["B"]["completed"]:
                judgments.append(None)   # decided by the completion rule: no judge needed
                continue
            if by is None:
                raise RuntimeError("no judge available for this pair")
            judgments.append(judge_pair(ctx, arms[first], arms[second], purpose, model=by))
        except Exception as e:
            log(f"{name}: trial {t['id']} judgment {purpose} failed: {type(e).__name__}: {e}")
            judgments.append(None)
        _ledger({"instance": name, "trial": t["id"], "by": t["by"], "kind": "judge", "state": i,
                 "order": first + second, "usd": round(_judge_usd(purpose), 6)})
    outcome, why = decide(arms, judgments)
    s.update(status="unjudged" if outcome == "unjudged" else "done", model=label, outcome=outcome, why=why,
             judgments=judgments,
             arms={k: {"completed": v["completed"], "exit": v["exit"], "ended": v["ended"], "seconds": v["seconds"],
                       "usd": v["usd"], "usage": v["usage"],
                       "criterion_claimed": ((v.get("episode") or {}).get("finish") or {}).get("criterion_met"),
                       "goal": (((v.get("episode") or {}).get("intent") or {}).get("goal") or "")[:200]}
                   for k, v in arms.items()})
    log(f"{name}: trial {t['id']} past cycle {i + 1}: {outcome} for the change ({why})")
    save(t)
    cache_path.unlink(missing_ok=True)   # judged: no arm of this pair is run again, its reads are not needed


def conclude(project: Path, t: dict) -> None:
    for s in t["states"]:
        if s["status"] == "pending":
            s.update(status="not run", why=f"still waiting after {STALE_H} h")
    outcomes = [s["outcome"] for s in t["states"] if s["status"] in ("done", "unjudged")]
    v = verdict(outcomes)
    rows = [json.loads(l) for l in jsonl_lines(LEDGER.read_text())] if LEDGER.exists() else []
    v["usd"] = round(sum(r.get("usd") or 0 for r in rows
                         if r.get("trial") == t["id"] and r.get("instance") == t["instance"]), 4)
    v["models"] = sorted({s["model"] for s in t["states"] if s.get("model")})
    t.update(status="done", verdict=v, finished=datetime.now().isoformat(timespec="seconds"))
    save(t)
    log(f"{t['instance']}: trial {t['id']} done — {v['label']} (W{v['W']} L{v['L']} T{v['T']} S{v['S']}, p={v['p']}, "
        f"${v['usd']:.2f})")
    deliver(project, t)


def report(t: dict) -> str:
    v = t.get("verdict") or {}
    lines = [f"Your trial {t['id']} is done.", "", f"Your hypothesis: {t['hypothesis']}", ""]
    if t["status"] == "rejected":
        lines += ["Verdict: **not run** — the proposed code failed the test gate, so no cycle was replayed.", "",
                  "```", (t.get("gate") or {}).get("output", "")[-2500:], "```"]
        return "\n".join(lines)
    n_judged = v.get("W", 0) + v.get("L", 0) + v.get("T", 0) + v.get("S", 0)
    split = f", and the judge's two readings disagreed on {v['S']}" if v.get("S") else ""
    lines.append(f"Verdict: **{v.get('label')}** — over {n_judged} replayed cycles the proposed change won "
                 f"{v.get('W')}, lost {v.get('L')}, tied {v.get('T')}{split} (sign test p = {v.get('p')}; 'better' or "
                 f"'worse' needs p ≤ {ALPHA}).")
    if v.get("unjudged"):
        lines.append(f"{v['unjudged']} cycle(s) could not be judged and do not count.")
    for who in ("you", "random"):
        part = [s for s in t["states"] if s.get("chosen_by") == who and s["status"] in ("done", "unjudged")]
        if part:
            o = [s["outcome"] for s in part]
            lines.append(f"- cycles {'you chose' if who == 'you' else 'drawn at random'}: won {o.count('win')}, "
                         f"lost {o.count('loss')}, tied {o.count('tie')}"
                         + (f", split {o.count('split')}" if "split" in o else ""))
    models = v.get("models") or []
    own = t["llm"].get("model")
    if any(m != own and m != "local" for m in models) and t["llm"]["local"]:
        k = sum(1 for s in t["states"] if s.get("model") not in (None, "local"))
        lines.append(f"- {k} of these cycles ran on {FALLBACK_MODEL}, not on your own model (the local model had no "
                     f"idle time for them, and a trial never takes yours): the change was measured there, and may act "
                     f"differently on your model.")
    lines += ["", "Per cycle (\"current\" = your code now, \"proposed\" = with the change):"]
    for j, s in enumerate(t["states"], 1):
        res = {"win": "proposed better", "loss": "current better", "tie": "no difference",
               "split": "the judge's two readings disagreed", "unjudged": "not judged"}.get(s.get("outcome"), s["status"])
        reason = _unblind(s.get("judgments") or [])
        lines.append(f"{j}. {s['ts'][:16]} ({'you chose it' if s.get('chosen_by') == 'you' else 'random'}; "
                     f"originally: {s.get('original_goal', '')[:100]}) — **{res}** ({s.get('why', '')}). {_cap(reason, 600)}")
    lines += ["", f"Cost: ${v.get('usd', 0):.2f}.", "", "Trialled files (sha256):"]
    lines += [f"- {f['path']}: {f['sha256'] or 'deleted'}" for f in t["files"]]
    note = {"worse": " Because the verdict is 'worse', if you adopt it anyway your probation will revert it on any "
                     "drop in judged success (instead of only a clear drop).",
            }.get(v.get("label"), "")
    lines += ["", "Nothing was applied. To adopt the change, make exactly this edit (the same lines removed and added) "
                  "— if a file moved on since, apply the edit to its current version. If the edit you keep is this "
                  "one, your probation knows this verdict." + note]
    return "\n".join(lines)


def _unblind(judgments: list) -> str:
    """The judge's reasoning with 'run 1/2' replaced by which version it was (judgments[0] had the current
    version first, judgments[1] the proposed one)."""
    for k, j in enumerate(judgments[:2]):
        if j:
            first, second = ("current", "proposed") if k == 0 else ("proposed", "current")
            text = j["reasoning"]
            for a, b in (("Run 1", f"the {first} run"), ("run 1", f"the {first} run"), ("Run 2", f"the {second} run"),
                         ("run 2", f"the {second} run"), ("first run", f"{first} run"),
                         ("second run", f"{second} run"), ("First run", f"The {first} run"),
                         ("Second run", f"The {second} run")):
                text = text.replace(a, b)
            return re.sub(r"(^|[.!?]\s+)the (current|proposed) run", lambda m: f"{m.group(1)}The {m.group(2)} run", text)
    return ""


def deliver(project: Path, t: dict) -> None:
    """The verdict goes to the instance's inbox (operator trials: only to the log and the record)."""
    if t["by"] != "instance" or t.get("delivered"):
        return
    if t["instance"] not in _instances(project):   # deleted: writing its inbox would recreate a half folder
        log(f"{t['instance']}: trial {t['id']} verdict not delivered: the instance no longer exists")
        return
    stamp = datetime.now()
    try:
        safe_write(project / "instances" / t["instance"],
                   f"inbox/{stamp:%Y%m%d-%H%M%S-%f}-from-supervisor-trial-{t['id']}.md",
                   f"From: supervisor\nTo: {t['instance']}\nDate: {stamp:%Y-%m-%d %H:%M}\n"
                   f"Subject: trial {t['id']} — {(t.get('verdict') or {}).get('label', t['status'])}\n\n{report(t)}\n")
        t["delivered"] = True
        save(t)
    except UnsafePath as e:
        log(f"{t['instance']}: trial {t['id']} verdict not delivered: {e}")


def _gate_job(project: Path, t: dict) -> None:
    ok, out = gate_check(project, t["instance"], t)
    t = load(t["instance"], t["id"])
    t["gate"] = {"ok": ok, "output": out[-4000:]}
    if getattr(out, "refused", False):
        _defer_refused(t)
        return
    t["status"] = "queued" if ok else "rejected"
    t["queued_at"] = datetime.now().isoformat(timespec="seconds")
    save(t)
    log(f"{t['instance']}: trial {t['id']} test gate {'passed' if ok else 'FAILED — not run'}")
    if not ok:
        deliver(project, t)


def _pair_job(project: Path, tid: str, name: str, i: int, model: str) -> None:
    t = load(name, tid)   # fresh: written only by this job while it runs (one pair per trial at a time)
    if t["states"][i]["status"] != "pending":
        return
    try:
        run_pair(project, t, i, model)
    except Exception as e:
        log(f"{name}: trial {tid} past cycle {i + 1} failed: {type(e).__name__}: {e}")
        t = load(name, tid)
        t["states"][i].update(status="unjudged", outcome="unjudged", why=f"replay failed: {e}"[:300])
        save(t)


def sweep_scratch(older_than_s: float = 2 * CYCLE_TIMEOUT_S) -> int:
    """Remove scratch copies left by a worker that was killed mid-replay (a scheduler restart kills its children
    before their `finally` runs; 25 were left on 2026-10-13). Only ones older than any replay can run."""
    base, n = Path(tempfile.gettempdir()), 0
    for d in list(base.glob("shaft-trial-*")):
        try:
            if d.is_dir() and not d.is_symlink() and time.time() - d.stat().st_mtime > older_than_s:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        except OSError:
            continue
    return n


def work(project: Path = PROJECT) -> int:
    """The trial worker: run the tests and every pair that may run now, conclude finished trials; return when
    nothing more can run now. One worker at a time (a lock). Pairs on cloud models run PARALLEL at a time, one
    pair per trial at a time (a trial's file has one writer); pairs on the local model one at a time."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    lock_path = SUP_DIR / "locks" / "trial-worker.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = lock_path.open("a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return 0
    try:
        log(f"trial worker: started (PARALLEL={PARALLEL} [{PARALLEL_SRC}] TRIALS_PER_DAY={TRIALS_PER_DAY} "
            f"[{TRIALS_PER_DAY_SRC}] DAILY_USD={DAILY_USD} [{DAILY_USD_SRC}] LOCAL_UNITS_PER_DAY="
            f"{LOCAL_UNITS_PER_DAY} [{LOCAL_UNITS_SRC}] LOCAL_WAIT_H={LOCAL_WAIT_H} [{LOCAL_WAIT_SRC}] "
            f"FALLBACK_MODEL={FALLBACK_MODEL} [{FALLBACK_SRC}])")
        if (swept := sweep_scratch()):
            log(f"trial worker: removed {swept} scratch copies left by an earlier worker")
        # Trials are keyed by (instance, id): ids are unique per instance only (wisp's and shaft's trials made in
        # the same second shared one, and wisp's never had its tests run, 2026-10-13).
        tried: set[tuple[str, str, int]] = set()   # a preempted pair waits for the next pass
        inflight: dict = {}                         # future -> ((instance, trial id), model)
        with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
            while True:
                busy = {key for key, _ in inflight.values()}
                for t in all_trials():
                    if t["status"] == "queued" and (t["instance"], t["id"]) not in busy and \
                            (all(s["status"] != "pending" for s in t["states"]) or _stale(t)):
                        conclude(project, t)
                local_running = any(m == "local" for _, m in inflight.values())
                # A draining scheduler (its restart, autonomy.drain_tick) waits for this worker: no new pair, the
                # running ones end; the next scheduler's worker picks the rest up.
                from .autonomy import parent_draining
                for t, i, model in ([] if parent_draining() else runnable(project)):
                    if len(inflight) >= PARALLEL:
                        break
                    key = (t["instance"], t["id"])
                    if key in busy or (*key, i) in tried or (model == "local" and local_running):
                        continue
                    tried.add((*key, i))
                    busy.add(key)
                    local_running |= model == "local"
                    fut = pool.submit(_gate_job, project, t) if i < 0 else \
                        pool.submit(_pair_job, project, t["id"], t["instance"], i, model)
                    inflight[fut] = (key, model)
                if not inflight:
                    return 0
                done, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
                for fut in done:
                    inflight.pop(fut)
                    if fut.exception():
                        log(f"trial worker: a job failed: {type(fut.exception()).__name__}: {fut.exception()}")
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


# -- what the instance (record, stats) and the operator see ----------------------------------------------------
def describe(t: dict) -> str:
    v = t.get("verdict") or {}
    done = sum(1 for s in t["states"] if s["status"] != "pending")
    head = f"- {t['id']} ({t['by']}) · {t['status']}"
    if t["status"] == "done":
        head += (f" · **{v.get('label')}** W{v.get('W')} L{v.get('L')} T{v.get('T')}"
                 + (f" S{v['S']}" if v.get("S") else "") + f" p={v.get('p')} · ${v.get('usd', 0):.2f}")
    elif t["status"] == "queued":
        head += f" · {done}/{len(t['states'])} past cycles replayed"
    files = ", ".join(f"{f['path']} ({(f['sha256'] or 'deleted')[:12]})" for f in t["files"])
    return f"{head}\n  hypothesis: {_cap(t['hypothesis'], 300)}\n  files: {files}"


def describe_all(name: str, before: datetime | None = None, limit: int = 20) -> str:
    ts = [t for t in all_trials(name) if before is None or datetime.fromisoformat(t["created"]) < before]
    return "\n".join(describe(t) for t in ts[-limit:])


def _edit(old: bytes | None, new: bytes | None) -> tuple:
    """What a change does to one file, wherever the file stands: (lines removed, lines added), each sorted.
    None for a file the change deletes or creates is an empty side."""
    a = (old or b"").decode(errors="replace").splitlines()
    b = (new or b"").decode(errors="replace").splitlines()
    removed, added = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            removed += a[i1:i2]
            added += b[j1:j2]
    return tuple(sorted(removed)), tuple(sorted(added)), new is None


def _bytes_or_none(root: Path, rel: str) -> bytes | None:
    """A plain file's bytes, read without following a link; None for anything else."""
    try:
        return safe_read_bytes(root, rel)
    except (OSError, UnsafePath):
        return None


def match(name: str, root: Path, kept: list[str], before: dict[str, bytes]) -> dict | None:
    """The finished trial whose change is the one the instance kept: the same files, each with the same lines
    removed and added — matched on the edit, not on whole files, because the rest of a file may have moved on
    between the trial and the adoption (wisp adopted its trialled sentence on top of a template merge that had
    landed in the same file meanwhile, 2026-10-13)."""
    now = {rel: _bytes_or_none(root, rel) for rel in kept}
    kept_edit = {rel: _edit(before.get(rel), now[rel]) for rel in kept}
    for t in reversed(all_trials(name)):
        if t["status"] != "done" or t["by"] != "instance" or {f["path"] for f in t["files"]} != set(kept):
            continue
        base, cand = _files(name, t["id"], "base"), _files(name, t["id"], "candidate")
        if all(_edit(base.get(rel), cand.get(rel)) == kept_edit[rel] for rel in kept):
            v = t["verdict"] or {}
            return {"id": t["id"], "verdict": v.get("label"), "W": v.get("W"), "L": v.get("L"), "T": v.get("T")}
    return None


def stats_lines(name: str) -> list[str]:
    ts = [t for t in all_trials(name) if t["by"] == "instance"]
    if not ts:
        return []
    out = ["", "## Trials of my proposed changes"]
    for t in ts[-8:]:
        v = t.get("verdict") or {}
        out.append(f"- {t['created'][:16]} {t['id']}: " + (
            f"{v.get('label')} (won {v.get('W')}, lost {v.get('L')}, tied {v.get('T')})" if t["status"] == "done"
            else t["status"]) + f" — {_cap(t['hypothesis'], 120)}")
    return out

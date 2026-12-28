"""Deterministic recall and retrieval scores on operator-approved questions."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import battery, jsonl, kill, protected, sandbox
from .core import (EMBED_PORT, HOME, PYTHON, SUP_DIR, git_wt, instance_root, knob, safe_mkdir, safe_read, whole)

EVERY_DAYS, _ = knob(
    "SHAFT_MEMORY_EXAM_EVERY_DAYS", "7", whole, "nights between scheduled memory exams (0: never scheduled)",
    group="Inbox and benchmarks", services=("runs", "scheduler", "web"))

KINDS = ("fact", "current")
METRICS = {"auto_recall": "Auto recall", "hit_at_5": "Hit@5", "hit_at_20": "Hit@20",
           "in_context": "In context", "stale_first": "Stale first"}
REQUIRED = {"id", "question", "kind", "expected", "said_at", "approved"}

# Import the instance's memory only in the sandbox. Remember a failure after
# recall even if the second search manages to reconnect.
DRIVER = """\
import json
import sys
from pathlib import Path
from shaft import memory

root = Path.cwd()
rows = []

def state():
    return getattr(memory, "mode", None), getattr(memory, "semantic_error", "")

for question in json.load(sys.stdin):
    recall = memory.recall(root, question)
    recall_state = state()
    hits = memory.search(root, question, k=20)
    search_state = state()
    states = (recall_state, search_state)
    if any(error or str(mode).startswith("words only") for mode, error in states):
        print(json.dumps({"status": "semantic_unavailable"}))
        break
    if not hits and not recall and all(mode == "" for mode, _ in states):
        # The template leaves mode empty when its corpus is empty. Check that
        # embeddings work even here so a blank mind can earn a valid zero.
        try:
            if not memory._embed([question], query=True)[0]:
                raise ValueError("empty embedding")
        except Exception:
            print(json.dumps({"status": "semantic_unavailable"}))
            break
    elif any(mode != "words + meaning" for mode, _ in states):
        print(json.dumps({"status": "semantic_unavailable"}))
        break
    rows.append([recall, [[hit.source, hit.text] for hit in hits]])
else:
    print(json.dumps({"status": "ok", "rows": rows}))
"""


class Invalid(ValueError):
    pass


def _path(name: str, file: str) -> Path:
    return SUP_DIR / "memory-exam" / battery.version_name(name) / file


def _object(pairs: list) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise Invalid("duplicate JSON field")
        obj[key] = value
    return obj


def _validate(row: dict, seen: set[str]) -> None:
    if not isinstance(row, dict) or not REQUIRED <= row.keys() or row.keys() - REQUIRED - {"stale"}:
        raise Invalid("expected id, question, kind, expected, said_at, approved, and optional stale")
    for field in ("id", "question", "said_at"):
        if not isinstance(row[field], str) or not row[field].strip():
            raise Invalid(f"{field} must be a nonempty string")
    if any(c.isspace() or not c.isprintable() for c in row["id"]):
        raise Invalid("id must be printable and contain no whitespace")
    if row["id"] in seen:
        raise Invalid("duplicate id")
    if row["kind"] not in KINDS:
        raise Invalid("kind must be fact or current")
    if not isinstance(row["approved"], bool):
        raise Invalid("approved must be a boolean")
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T.+)?", row["said_at"]):
            raise ValueError
        datetime.fromisoformat(row["said_at"])
    except ValueError:
        raise Invalid("said_at must be an ISO date or timestamp") from None
    for field in ("expected", "stale"):
        patterns = row.get(field, [])
        required = field == "expected" or row["kind"] == "current"
        if not isinstance(patterns, list) or bool(patterns) != required:
            raise Invalid(f"{field} must be {'a nonempty' if required else 'an empty'} list")
        for pattern in patterns:
            if not isinstance(pattern, str) or not pattern.strip():
                raise Invalid(f"{field} entries must be nonempty regex strings")
            try:
                re.compile(pattern)
            except (re.error, OverflowError, RecursionError) as err:
                raise Invalid(f"{field} has an invalid regex ({err})") from None
    seen.add(row["id"])


def load_questions(name: str) -> list[dict]:
    path = _path(name, "questions.jsonl")
    rows, seen = [], set()
    lines = path.read_bytes().split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
            _validate(row, seen)
            json.dumps(row, ensure_ascii=False).encode("utf-8")  # reject unpaired Unicode surrogates
        except (ValueError, RecursionError) as err:
            raise Invalid(f"{path}, row {number}: {err}") from None
        rows.append(row)
    return rows


def question_hash(rows: list[dict]) -> str:
    data = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _found(patterns: list[str], text: str) -> bool:
    """Any pattern matches, whatever the case and however the passage's lines are wrapped."""
    flat = " ".join(text.split())
    return any(re.search(pattern, flat, re.I) for pattern in patterns)


def _ranks(row: dict, passages: list[str]) -> tuple[int | None, int | None]:
    """Where the expected and the outdated value first appear, counted from 1. A passage holding both counts for the
    expected one only: a superseded note names what replaced it, so its reader sees which value is current."""
    first = next((i for i, text in enumerate(passages, 1) if _found(row["expected"], text)), None)
    old = next((i for i, text in enumerate(passages, 1)
                if _found(row.get("stale", []), text) and not _found(row["expected"], text)), None)
    return first, old


def _recalled(recall: str) -> list[str]:
    """The passages of an automatic recall, one a line, without the line that introduces them or their sources. An
    instance that lays its recall out its own way has every line read."""
    lines = recall.splitlines()
    return [re.sub(r"^- \[[^\]]*\] ", "", line) for line in lines if line.startswith("- [")] or lines


def _before(expected: int | None, stale: int | None) -> bool:
    return expected is not None and (stale is None or expected < stale)


def score(row: dict, recall: str, hits: list, context: tuple[str, str]) -> dict:
    first, old = _ranks(row, [text for _, text in hits[:20]])
    passed = _before(first, old)
    return {
        "id": row["id"], "first_rank": first, "stale_rank": old,
        "auto_recall": _before(*_ranks(row, _recalled(recall))),
        "hit_at_5": passed and first <= 5, "hit_at_20": passed,
        "stale_first": old is not None and not passed,
        "in_context": any(_found(row["expected"], line) for text in context for line in text.splitlines()),
    }


def _interval(count: int, total: int) -> tuple[float, float]:
    z = 1.959963984540054
    p = count / total
    scale = 1 + z * z / total
    center = (p + z * z / (2 * total)) / scale
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * total)) / total) / scale
    return max(0, center - margin), min(1, center + margin)


def results(name: str) -> list[dict]:
    return jsonl.rows(_path(name, "results.jsonl"))


def compare(current: dict, earlier: list[dict]) -> dict | None:
    if current["status"] != "scored":
        return None
    previous = next((r for r in reversed(earlier)
                     if r["status"] == "scored" and r["question_hash"] == current["question_hash"]), None)
    if previous is None:
        return None
    old = {row["id"] for row in previous["outcomes"] if row["hit_at_20"]}
    new = {row["id"] for row in current["outcomes"] if row["hit_at_20"]}
    gained, lost = sorted(new - old), sorted(old - new)
    n = len(gained) + len(lost)
    p = min(1.0, 2 * sum(math.comb(n, k) for k in range(min(len(gained), len(lost)) + 1)) / (1 << n))
    return {"previous_at": previous["at"], "gained": gained, "lost": lost, "p": p}


def _launch(root: Path, real: Path, questions: list[str], check) -> dict:
    # Same sandbox, interpreter and embedding endpoint as battery._exam.
    # This driver receives no model port, broker, grants or secrets.
    profile = root.parent / "memory-exam.sb"
    profile.write_text(sandbox.profile(root, HOME, [EMBED_PORT], env_root=real))
    safe_mkdir(root, ".tmp")
    env = sandbox.agent_env(os.environ, SHAFT_ROOT=str(root), TMPDIR=str(root / ".tmp"),
                            SHAFT_EMBED_URL=f"http://127.0.0.1:{EMBED_PORT}/v1/embeddings")
    cmd = sandbox.wrap(profile, [PYTHON, "-E", "-s", "-c", DRIVER])
    with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out:
        inp.write(json.dumps(questions).encode("ascii"))
        inp.seek(0)
        check()
        proc = subprocess.Popen(cmd, cwd=root, env=env, stdin=inp, stdout=out, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            while proc.poll() is None:
                check()
                time.sleep(0.25)
            check()
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
        if proc.returncode:
            raise Invalid(f"memory driver exited with status {proc.returncode}")
        try:
            return json.loads(battery._tail(out).rpartition("\n")[2])
        except ValueError:
            raise Invalid("memory driver returned invalid JSON") from None


def _returned(payload: dict, count: int) -> list:
    if isinstance(payload, dict) and payload.get("status") == "semantic_unavailable":
        raise Invalid("semantic search unavailable in the instance's memory code (see shaft embed status)")
    data = payload.get("rows") if isinstance(payload, dict) and payload.get("status") == "ok" else None
    if not isinstance(data, list) or len(data) != count:
        raise Invalid("memory driver returned an unexpected number of answers")
    for row in data:
        if (not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str)
                or not isinstance(row[1], list) or len(row[1]) > 20
                or any(not isinstance(hit, list) or len(hit) != 2 or any(not isinstance(s, str) for s in hit)
                       for hit in row[1])):
            raise Invalid("memory driver returned an invalid answer")
    return data


def _remove(root: Path) -> None:
    try:
        # The holder is supervisor-created and outside the child's writable root.
        kill.end_left_in(root.parent, orphans_only=False)
    finally:
        protected.remove(root)


def _counts(questions: list[dict], outcomes: list[dict]) -> dict:
    groups = {"all": outcomes, **{kind: [] for kind in KINDS}}
    for question, outcome in zip(questions, outcomes):
        groups[question["kind"]].append(outcome)
    return {kind: {"total": len(rows), **{metric: sum(row[metric] for row in rows) for metric in METRICS}}
            for kind, rows in groups.items()}


def run(name: str, label: str = "", drafts: bool = False, *, scheduled: bool = False, stopped=lambda: False) -> dict:
    from .runner import RunRefused, replying, run_lock
    name = battery.version_name(name)
    real = instance_root(name)
    with run_lock(name, wait=False, kind="memory-exam"):
        if replying(name):
            raise Invalid("a reply to the operator needs the instance")
        now = datetime.now()
        deadline = time.time() + battery.ITEM_TIMEOUT_S
        if scheduled:
            start, end = battery.window(now)
            if not start <= now < end or not _elapsed(name, now):
                raise Invalid("the scheduled memory exam is no longer due")
            deadline = min(deadline, end.timestamp())

        def check():
            if stopped() or time.time() >= deadline or replying(name):
                raise Invalid("memory exam interrupted by a stop, its deadline, or a waiting reply")

        questions = [row for row in load_questions(name) if row["approved"] or drafts]
        if not questions:
            raise Invalid("no questions selected (approve a row or use --drafts)")
        result = {
            "at": now.isoformat(timespec="seconds"), "label": label, "drafts": drafts,
            "commit": git_wt(real, "rev-parse", "HEAD").stdout.strip(),
            "question_hash": question_hash(questions), "outcomes": [],
        }
        try:
            for left in battery.exam_dir(name).glob("item-*"):
                if left.is_dir() and not left.is_symlink():
                    _remove(left / name)
            check()
            root = battery.make_exam_copy(name, real, check=check)
            try:
                context = tuple(safe_read(root, path, "", errors="replace")
                                for path in ("memory/facts.md", "self/self.md"))
                data = _returned(_launch(root, real, [q["question"] for q in questions], check), len(questions))
                outcomes = []
                for q, (recall, hits) in zip(questions, data):
                    check()
                    outcomes.append(score(q, recall, hits, context))
            finally:
                _remove(root)
            result.update(status="scored", outcomes=outcomes, counts=_counts(questions, outcomes))
        except Invalid as err:
            result.update(status="invalid", error=str(err))
        except (OSError, RunRefused, battery.UnsafePath, battery.TreeTooBig):
            result.update(status="invalid", error="could not prepare, run, or remove the sandbox copy")
        jsonl.append_locked(_path(name, "results.jsonl"), [json.dumps(result) + "\n"])
        return result


def _elapsed(name: str, now: datetime) -> bool:
    if EVERY_DAYS <= 0:
        return False
    def days(status=None):
        last = next((r for r in reversed(results(name))
                     if not r.get("drafts") and (status is None or r.get("status") == status)
                     and isinstance(r.get("at"), str)), None)
        return None if last is None else (now.date() - datetime.fromisoformat(last["at"]).date()).days
    scored, tried = days("scored"), days()   # an invalid run is tried again the next night, not a week later
    return (scored is None or scored >= EVERY_DAYS) and (tried is None or tried >= 1)


def due(name: str, now: datetime) -> bool:
    if EVERY_DAYS <= 0:
        return False
    start, end = battery.window(now)
    if not start <= now < end or not _elapsed(name, now):
        return False
    try:
        return any(row["approved"] for row in load_questions(name))
    except (OSError, Invalid):
        return False


def report(name: str) -> str:
    saved = results(name)
    if not saved:
        return "No memory exam results."
    lines = ["Recent memory exams (newest first)"]
    for row in reversed(saved[-5:]):
        if row["status"] == "scored":
            counts = row["counts"]["all"]
            status = f"Hit@20 {counts['hit_at_20']}/{counts['total']}"
        else:
            status = row["status"]
        lines.append(f"{row['at']}  {row['commit'][:12]}  {row['question_hash'][:12]}  {status}"
                     + (f"  {row['label']}" if row["label"] else ""))
    latest = saved[-1]
    if latest["status"] != "scored":
        lines.append(f"Latest exam invalid: {latest['error']}")
    index = next((i for i in range(len(saved) - 1, -1, -1) if saved[i]["status"] == "scored"), None)
    if index is None:
        return "\n".join(lines)
    current = saved[index]
    lines += [f"Scores for {current['at']} (Wilson 95% intervals)",
              f"{'Kind':<8} {'Metric':<13} {'Hits / N':>10} {'Percent':>9} {'95% interval':>19}"]
    for kind, counts in current["counts"].items():
        total = counts["total"]
        for metric, title in METRICS.items():
            if metric == "stale_first" and kind != "current":
                continue
            hits = counts[metric]
            if total:
                low, high = _interval(hits, total)
                lines.append(f"{kind:<8} {title:<13} {hits:>4}/{total:<5} {hits / total:>9.1%}"
                             f" {low:>8.1%}–{high:<8.1%}")
            else:
                lines.append(f"{kind:<8} {title:<13}       0/0         —                   —")
    if pair := compare(current, saved[:index]):
        lines += [f"Paired hit@20 against {pair['previous_at']} (same question hash)",
                  f"Gained: {', '.join(pair['gained']) or 'none'}",
                  f"Lost: {', '.join(pair['lost']) or 'none'}",
                  f"Exact two-sided sign test p={pair['p']:.6g}"]
    else:
        lines.append("No earlier scored result with this question hash.")
    return "\n".join(lines)

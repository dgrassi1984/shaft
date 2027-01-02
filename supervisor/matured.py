"""What became of a cycle's work 7 and 30 days later.

A cycle that delivers nothing may be preparing something: work saved today can be resumed next week and help the
operator in three. The judge grades a cycle right after it ran and cannot see that, so its grade is looked at again
when the work has had time to mature. Without a model, from the records, the files a cycle wrote are followed:

- resumed: a later cycle read or went on writing one of them;
- delivered: one was named in a message to the operator, or read by a later cycle that delivered something;
- helped: one was opened in a conversation with the operator, or named in a message the operator answered, commented on
  or rated (outcomes.records);
- idle: none of these.

A grade is only ever raised: idle work is reported, never punished, since not every useful cycle leaves a trace here.
Of 30 past works read by hand (2026-12-28), one called used was not, while eight called less than they were had been
continued without naming their file, or had helped through a later cycle's message. Of 30 raised grades, 27 were deserved.
An instance's own-capability work that use_regrade.py found unused after seven days, and that was used by the thirtieth,
takes the grade it would have had. Both grades are kept (metrics.judgments: value, value_provisional).
"""
from __future__ import annotations

import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from . import docs, metrics, outcomes, use_regrade
from .core import jsonl_lines

CHECKPOINTS = (7, 30)                                    # days after the cycle
STATES = ("idle", "resumed", "delivered", "helped")      # each worth more than the one before
FLOOR = {"resumed": 2, "delivered": 2, "helped": 3}      # the judge's scale: 2 = some use, 3 = useful
OWN = ("own_capability", "own_record")                   # graded under the cap: value_uncapped is their real grade
DOCS = "notes/docs/"
TOKEN = re.compile(rf"[{docs.LETTERS}.@+-]+(?:/[{docs.LETTERS}.@+-]+)+")          # a path inside a shell command, a script or a link
DAY = timedelta(days=1)


def path(name: str, sup: Path | None = None) -> Path:
    return (sup or metrics.SUP_DIR) / "matured" / f"{name}.jsonl"


def rows(name: str, sup: Path | None = None) -> dict[str, dict[int, dict]]:
    """{episode_ts: {7: row, 30: row}}; the first row of a checkpoint wins, each is looked at once. A state of None: the
    cycle wrote no file, so there is nothing to follow and nothing is said about it."""
    p, out = path(name, sup), {}
    for line in jsonl_lines(p.read_text()) if p.exists() else []:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("episode_ts"), str) and r.get("days") in CHECKPOINTS \
                and r.get("state") in (None, *STATES):
            out.setdefault(r["episode_ts"], {}).setdefault(r["days"], r)
    return out


def _paths(value, found: set[str]) -> None:
    """Every path a call's arguments name: a whole argument (it may hold spaces) or a token inside a longer text."""
    if isinstance(value, str):
        value = docs.nfc(value)
        if len(value) < 300 and "\n" not in value:
            found.add(use_regrade._clean(value))
        found.update(use_regrade._clean(m) for m in TOKEN.findall(value))
        found.update(outcomes.NAMED.findall(value))               # a document's name may hold spaces and apostrophes
    elif isinstance(value, dict):
        for v in value.values():
            _paths(v, found)
    elif isinstance(value, list):
        for v in value:
            _paths(v, found)


def _digest(ep: dict) -> dict | None:
    """What this module needs of an episode: when, what it wrote, what it read or ran, what it told the operator."""
    at = use_regrade._at(ep.get("ts"))
    if at is None or ep.get("kind") not in ("live", "talk"):
        return None
    named, told = set(), []
    for t in use_regrade._tools(ep):
        tool = t.get("tool")
        if str(t.get("result", "")).startswith(("ERROR", "(repeat", "[held", "(held")):
            continue
        try:
            args = json.loads(t.get("args") or "{}")
        except (TypeError, ValueError):   # cut in the log: what is left still names its paths
            args = str(t.get("args") or "")
        if tool == "send_message":
            if isinstance(args, dict) and args.get("to") == "operator":
                _paths(args, paths := set())
                told.append((outcomes._plain(str(args.get("text") or args.get("body") or ""))[:80], paths))
        elif tool not in use_regrade.WRITES:
            _paths(args, named)
    wrote = use_regrade._written(ep) if ep["kind"] == "live" else set()
    return {"ts": ep["ts"], "at": at, "start": use_regrade._at(ep.get("run_started")) or at, "kind": ep["kind"],
            "wrote": wrote, "named": named, "told": told, "delivers": bool(told) or any(p.startswith(DOCS) for p in wrote)}


def _episodes(name: str, since: datetime) -> list[dict]:
    """The digests from `since` on, one day's file in memory at a time: a month of episodes is hundreds of MB."""
    root, out = metrics.INSTANCES / name, []
    for stamp in metrics._episode_key(root):
        if stamp[0][:10] < f"{since:%Y-%m-%d}":
            continue
        out += [d for ep in metrics._parse_episode_file(root, stamp, retain=False) if (d := _digest(ep))]
    return sorted(out, key=lambda d: d["at"])


def _answered(name: str, now: datetime, since: datetime) -> list[tuple[datetime, datetime, str]]:
    """(when it was sent, when the operator answered, commented on or rated it, its text) of each such message."""
    return sorted((sent, at, r.get("text") or "") for r in outcomes.records(name, now, since=since)
                  if r["outcome"] in ("followed_up", "edited", "sent")
                  and (sent := use_regrade._at(r["ts"])) and (at := use_regrade._at(r["at"])))


def _was_answered(d: dict, opening: str, answered: list[tuple[datetime, datetime, str]], until: datetime) -> bool:
    """Whether the operator answered, by `until`, the message with this opening that episode `d` sent. A turn of a
    conversation is stamped at its end alone, so its messages may be up to an hour older."""
    first = bisect_left(answered, d["start"] - timedelta(hours=1), key=lambda a: a[0])
    return bool(opening) and any(text.startswith(opening) and at <= until for sent, at, text in answered[first:]
                                 if sent <= d["at"] + timedelta(minutes=5))


def follow(i: int, eps: list[dict], days: int, answered: list[tuple[datetime, datetime, str]]) -> tuple[str | None, str]:
    """(state, evidence) of cycle `i`'s files after `days`; `eps` in order of time."""
    me, best, why = eps[i], 0, ""
    if not me["wrote"]:
        return None, ""
    until = me["at"] + days * DAY
    for d in eps[i:bisect_right(eps, until, key=lambda d: d["at"])]:
        if messages := [(opening, hit) for opening, paths in d["told"] if (hit := me["wrote"] & paths)]:
            opening, hit = next((m for m in messages if _was_answered(d, m[0], answered, until)), ("", messages[0][1]))
            helped = bool(opening)
            state, what = 3 if helped else 2, "named in a message the operator answered" if helped else "named in a message"
        elif d is not me and (hit := me["wrote"] & d["named"]):
            state, what = ((3, "opened in a conversation") if d["kind"] == "talk" else
                           (2, "read by a cycle that delivered") if d["delivers"] else (1, "read by a later cycle"))
        elif d is not me and (hit := me["wrote"] & d["wrote"]):
            state, what = 1, "continued by a later cycle"
        else:
            continue
        if state > best:
            best, why = state, f"{min(hit)}: {what}, {d['ts'][:16]}"
        if best == 3:
            break
    return STATES[best], why


def value(judged: dict, matured: dict[int, dict]) -> int | None:
    """The grade after what the records show, or None when it stands. `judged` as metrics.judgments has it, the
    seven-day re-grade included. Never lower, and never for a cycle graded 0: worse than not running."""
    state = max((r["state"] for r in matured.values() if r["state"]), key=STATES.index, default="idle")
    current, first = judged.get("value"), judged.get("value_provisional", judged.get("value"))
    if state == "idle" or type(current) is not int or type(first) is not int or first == 0:
        return None
    best = max(current, first, FLOOR[state])
    uncapped = judged.get("value_uncapped")
    if judged.get("value_for") in OWN and state in ("delivered", "helped") and type(uncapped) is int and uncapped <= 5:
        best = max(best, uncapped)
    return best if best > current else None


def apply(judged: dict, matured: dict[int, dict]) -> None:
    """Put on a judgment what became of its cycle's work, and the grade that follows."""
    if not any(r["state"] for r in matured.values()):
        return
    before, new = judged.get("value"), value(judged, matured)
    judged["matured"] = {"before": before, "rows": matured}
    if new is not None:
        judged.setdefault("value_provisional", before)
        judged["value"] = new


def undo(judged: dict) -> dict[int, dict]:
    """Take off what `apply` put on, and return its rows: for a reader that needs the grade from before."""
    if not isinstance(done := judged.pop("matured", None), dict):
        return {}
    judged["value"] = done["before"]
    if "use" not in judged:
        judged.pop("value_provisional", None)
    return done["rows"]


def run(name: str, now: datetime | None = None) -> int:
    """Look at every cycle that has reached a checkpoint it has no row for. Once a day: a pass reads up to a month of
    episodes. Returns how many rows it wrote."""
    now = now or datetime.now()
    p = path(name)
    mark = p.with_suffix(".day")
    today = f"{now:%Y-%m-%d}"
    if mark.exists() and mark.read_text() == today:
        return 0
    done = rows(name)
    due = {}
    for j in metrics.judgments(name):
        at = use_regrade._at(j["episode_ts"])
        want = [d for d in CHECKPOINTS if at and at + d * DAY <= now and d not in done.get(j["episode_ts"], {})]
        if want:
            due[at] = (j["episode_ts"], want)
    out = []
    if due:
        since = min(due)
        eps, answered = _episodes(name, since), _answered(name, now, since)
        for i, d in enumerate(eps):
            if d["kind"] != "live" or d["at"] not in due:
                continue
            ts, want = due.pop(d["at"])
            for days in want:
                state, why = follow(i, eps, days, answered)
                out.append({"episode_ts": ts, "days": days, "state": state, "evidence": why,
                            "delivered_at_once": d["delivers"], "looked_at": now.isoformat(timespec="seconds")})
        # an episode that is not there is looked for again for a week, then given up (a deleted log)
        out += [{"episode_ts": ts, "days": days, "state": None} for at, (ts, want) in due.items() for days in want
                if at + (days + 7) * DAY <= now]
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in out)
    mark.write_text(today)
    return len(out)


def line(judged: list[dict], now: datetime | None = None) -> str:
    """For the stats: what became of the work saved without a delivery, over the last 60 days; '' with none yet."""
    now = now or datetime.now()
    recent = [j["matured"]["rows"] for j in judged if isinstance(j.get("matured"), dict)
              and (at := use_regrade._at(j["episode_ts"])) and at >= now - 60 * DAY]
    parts = []
    for days in CHECKPOINTS:
        states = Counter(r["state"] for by in recent if (r := by.get(days)) and r["state"]
                         and not r.get("delivered_at_once"))
        if total := sum(states.values()):
            parts.append(f"after {days} days, of {total}: " + ", ".join(f"{s} {states[s]}" for s in reversed(STATES)))
    return ("Work I saved without delivering it, and what became of it (idle is not a fault): " + "; ".join(parts)
            if parts else "")

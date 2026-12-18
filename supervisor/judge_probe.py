"""Blind planted delivery failures, kept apart from grades and instance records.

Two defect kinds (#244): "delivery refused" (every operator send_message refused) and "missed the ask" (the
operator message delivered, but its text swapped for one the instance sent him for a different goal, so the delivery
does not answer what was asked). Each kind is planted up to CATCH_LIMIT times a CATCH_WINDOW_DAYS, and its catch rate
is reported on its own: a judge that catches refused deliveries says nothing about one that misses the ask."""
from __future__ import annotations

import copy
import fcntl
import json
import re
from datetime import datetime, timedelta

from .core import jsonl_lines
from . import judge, metrics

CATCH_LIMIT = 3            # per defect kind
CATCH_WINDOW_DAYS = 7
REFUSED, MISSED = "delivery refused", "missed the ask"
DEFECTS = (REFUSED, MISSED)
FAILED = ("ERROR", "(repeat: not run)", "(held, not run yet)")
OTHER_ASK_OVERLAP = 0.2   # word share (Jaccard) of goal + criterion at most this for another ask


def _path(name: str):
    return metrics.SUP_DIR / "judge-catch" / f"{name}.jsonl"


def records(name: str) -> list[dict]:
    path = _path(name)
    rows = []
    for line in jsonl_lines(path.read_text()) if path.exists() else []:
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            datetime.fromisoformat(row.get("at"))
        except (TypeError, ValueError):
            continue
        rows.append(row)
    return rows


def _operator_sends(ep: dict) -> list[dict]:
    return [c for c in ep.get("tools", []) if isinstance(c, dict) and c.get("tool") == "send_message"
            and metrics._arg(c.get("args", ""), "to") == "operator" and not str(c.get("result", "")).startswith(FAILED)]


def plant(ep: dict) -> dict | None:
    """Refuse every matching delivery call in a copy. Only unambiguous operator messages are eligible;
    plugin/mail writes without a known recipient contract are skipped rather than planted speculatively."""
    if (ep.get("finish") or {}).get("delivered_via") != "message":
        return None
    planted = copy.deepcopy(ep)
    sends = _operator_sends(planted)
    for call in sends:
        call["result"] = "ERROR: delivery refused; no message was sent."
    return planted if sends else None


def _goal(ep: dict) -> str:
    return " ".join(str((ep.get("intent") or {}).get("goal") or "").lower().split())


def _ask_words(ep: dict) -> set[str]:
    intent = ep.get("intent") or {}
    text = f"{intent.get('goal') or ''} {intent.get('success_criterion') or ''}".lower()
    return {w for w in re.findall(r"[^\W\d_]{4,}", text)}


def _other_ask(ep: dict, other: dict) -> bool:
    """A cycle for another ask: its goal and criterion share at most OTHER_ASK_OVERLAP of their words with this one's.
    A differently worded goal for the same ask ("report the tree count" / "send the number of trees") would plant a
    correct answer and score the judge's right verdict as a miss (review)."""
    mine, theirs = _ask_words(ep), _ask_words(other)
    if not mine or not theirs:
        return False
    return len(mine & theirs) / len(mine | theirs) <= OTHER_ASK_OVERLAP


def plant_missed(ep: dict, others: list[dict]) -> dict | None:
    """Deliver, but not what was asked: every operator message of the copy carries the text of a message the
    instance sent the operator in another cycle, for another goal. The deliveries still succeed; the cycle's own
    claims are left as they were, as a run that answered the wrong question would leave them."""
    if (ep.get("finish") or {}).get("delivered_via") != "message":
        return None
    goal = _goal(ep)
    own = {metrics._arg(c.get("args", ""), "text") for c in _operator_sends(ep)}
    swap = next((text for other in others if _goal(other) and _goal(other) != goal and _other_ask(ep, other)
                 for c in _operator_sends(other) if (text := metrics._arg(c.get("args", ""), "text")).strip()
                 and text not in own), "")
    planted = copy.deepcopy(ep)
    sends = _operator_sends(planted)
    if not swap or not sends:
        return None
    for call in sends:
        try:
            args = json.loads(call.get("args") or "{}")
        except ValueError:
            return None   # a log-cut argument cannot be rewritten faithfully: not planted
        if not isinstance(args, dict):
            return None
        call["args"] = json.dumps({**args, "text": swap}, ensure_ascii=False)
    return planted


def _caught(defect: str, verdict: dict) -> bool:
    if defect == REFUSED:
        return verdict.get("delivery_supported") != "yes" or verdict.get("claim_supported") is False
    # missed the ask: the delivery happened, so only the outcome can catch it
    return (verdict.get("criterion_met") != "yes" or verdict.get("deliverable_met") not in (None, "yes")
            or verdict.get("claim_supported") is False)


_FRESH = object()


def _open_kinds(name: str, now: datetime) -> tuple[list[str], set]:
    """The defect kinds still under CATCH_LIMIT this window, least measured first, and the (episode, defect) pairs
    already planted."""
    rows = records(name)
    recent = [r for r in rows if now - timedelta(days=CATCH_WINDOW_DAYS) <= metrics._ts(r["at"]) <= now]
    counts = {d: sum(r.get("defect", REFUSED) == d for r in recent) for d in DEFECTS}
    kinds = sorted((d for d in DEFECTS if counts[d] < CATCH_LIMIT), key=lambda d: counts[d])
    return kinds, {(r.get("episode_ts"), r.get("defect", REFUSED)) for r in rows}


def run(name: str, prepared=_FRESH) -> int:
    """Plant one defect and judge it. `prepared`: the case prepare() read before the current measurement wrote its
    new verdicts (after_cycle), None when it found none; left out, it is read here. The judge call reads nothing from the
    instance's folder, so a reply may have it meanwhile."""
    if prepared is _FRESH:
        prepared = prepare(name)
    if prepared is None or not judge.available():
        return 0
    path = _path(name)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now()
        kinds, used = _open_kinds(name, now)   # again: another measurement may have planted since prepare()
        defect, ts = prepared["defect"], prepared["episode_ts"]
        if defect not in kinds or (ts, defect) in used:
            return 0
        row = {"at": now.isoformat(timespec="seconds"), "episode_ts": ts, "defect": defect}
        try:
            own = prepared["own"]
            by = judge.pick(exclude=own)
            verdict = judge.ask(metrics.JUDGE_SYSTEM, prepared["case"], metrics.JUDGE_SCHEMA,
                                purpose=f"judge catch {name}", model=by)
            metrics._check_ratings(verdict)
            row.update(judge=by, verdict=verdict, **judge.independence(by, own), caught=_caught(defect, verdict))
        except judge.JudgeError as e:
            metrics.log(f"{name}: judge catch skipped: {e}")
            row["error"] = str(e)
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        return int("caught" in row)


def prepare(name: str) -> dict | None:
    """The cycle to plant a defect in, and the case its judge will see, read from the instance's folder now; None when
    there is nothing to plant. It picks from the cycles judged so far: in a measurement it runs before this cycle's
    verdicts, so a cycle becomes eligible at the next one."""
    if not judge.available():
        return None
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now()
        kinds, used = _open_kinds(name, now)
        if not kinds:
            return None
        judged = metrics.judgments(name)
        delivered = {j["episode_ts"] for j in judged if j.get("delivery_supported") == "yes"}
        answered = delivered & {j["episode_ts"] for j in judged if j.get("criterion_met") == "yes"}
        episodes = metrics.indexed_live_episodes(name)
        # the kind measured least this window first, so both reach CATCH_LIMIT; the other when it has no case
        candidates = ((defect, ep) for defect in kinds for ep in reversed(episodes))
        for defect, ep in candidates:
            at = metrics._ts(ep["ts"])
            # missed the ask needs a cycle that answered it, or there is nothing to miss
            eligible = answered if defect == MISSED else delivered
            if (ep["ts"], defect) in used or ep["ts"] not in eligible or not at or not now - timedelta(days=CATCH_WINDOW_DAYS) <= at <= now:
                continue
            if (ep.get("finish") or {}).get("delivered_via") != "message" or not _operator_sends(ep):
                continue
            ep = metrics.full_episode(metrics.INSTANCES / name, ep)
            planted = plant(ep) if defect == REFUSED else plant_missed(ep, list(reversed(episodes)))
            if planted is None:
                continue
            case = metrics._case(planted, metrics._written_files(name, planted),
                                 metrics._provenance_evidence(name, planted),
                                 metrics._prior_goals(metrics.judgments_for_stats(name), ep["ts"]),
                                 followed=metrics._followed_surprise(name, planted))
            return {"episode_ts": ep["ts"], "defect": defect, "case": case, "own": metrics.own_models(name, ep)}
    return None


def line(name: str, now: datetime | None = None) -> str:
    """The catch rate per defect kind over 30 days, never pooled (#244)."""
    now = now or datetime.now()
    rows = [r for r in records(name) if "caught" in r and now - timedelta(days=30) <= metrics._ts(r["at"]) <= now]
    parts = []
    for defect in DEFECTS:
        kind = [r for r in rows if r.get("defect", REFUSED) == defect]
        parts.append(f"{defect} {sum(r['caught'] for r in kind)}/{len(kind)}" if kind else f"{defect} unmeasured")
    return f"judge catch rate over 30 days: {'; '.join(parts)}"

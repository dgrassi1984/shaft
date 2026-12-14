"""My candidate goals at a live cycle's start (review G2, G5): a deterministic slate of up to MAX from my records — my
inbox, overdue commitments, projects at risk, my last cycle's next action, the top open surprise, my open improvement
items — each with the value the judge gave a similar earlier goal, if one was graded. Up to two overdue promises to
the operator lead, then urgent event preparation, the operator's messages and queued work, then one of each kind before
the rest. I still choose.

Idle time (#15): with my inbox empty and no commitment overdue, nothing for the operator is due, and my improvement items
come first — up to IDLE_IMPROVEMENTS of them, above the re-checks of the operator's unchanged matters. A third of my
cycles were idle-timer wakes spent asking "anything new?" while a backlog of my own tool work sat untouched.

Never how often similar goals were met: declare_intent's result is what the v3 confirm step reads, and a success rate
anywhere before it would be a second base rate, outside the paired test that measures the first (forecast.text).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import commitments, forecast, improvements, learning_progress, projects, surprises, x_probes

MAX = 6
TEXT_CHARS = 140
KINDS = ("inbox", "commitment", "project", "next action", "surprise", "improvement")
IDLE_IMPROVEMENTS = 3


def _flat(text, n: int = TEXT_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _inbox(inbox: list[tuple[str, str]], now: datetime) -> list[tuple[str, str, bool]]:
    """(ref, text, leads): urgent preparation, the operator's messages and queued work lead; the rest takes its turn."""
    from .live import event_preparation, from_operator, headers, is_queued

    def order(message: tuple[str, str]) -> tuple[int, float, str]:
        name, text = message
        if event_preparation(name):
            try:
                start = datetime.fromisoformat(dict(headers(text)[0]).get("Event-Start", ""))
                seconds = start.timestamp() - now.timestamp()
            except (ValueError, OSError, OverflowError):
                return 3, 0, name
            if 0 <= seconds < 2 * 3600:
                return 0, seconds, name
            return 3, 0, name
        if from_operator(name):
            return 1, 0, name
        if is_queued(name, text):
            return 2, 0, name
        return 4, 0, name

    out = []
    for name, text in sorted(inbox, key=order):
        leads = order((name, text))[0] < 3
        fields, body = headers(text)
        sender = dict(fields).get("From") or name.rpartition("-from-")[2].removesuffix(".md") or "?"
        ref = "origin operator, " if from_operator(name) else ""
        out.append((f"{ref}origin_ref inbox/{name}", f"from {_flat(sender, 40)}: {_flat(body)}", leads))
    return out


def _commitments(root: Path, now: datetime) -> list[tuple[str, str, bool]]:
    return [(f"commitment {it['id']}", f"overdue promise to {it['made_to']} (due {it['due'][:16]}): "
             f"{_flat(it['promise'])}", it["made_to"] == "operator") for it in commitments.overdue(root, now)]


def _projects(root: Path, now: datetime) -> list[tuple[str, str]]:
    """Its name, status and deadline: the judged streak and budgets stay in my context's projects section."""
    out = []
    for pid, row in projects.at_risk(root, now):
        status, _, rest = row.removeprefix(f"- {pid} ").partition("; ")
        out.append((f"project={pid}", _flat(f"{status}; {rest.partition('; ')[0]}")))
    return out


def _next_action(root: Path) -> list[tuple[str, str]]:
    """My newest live cycle's next action, if it gave one (an older one was superseded by that cycle)."""
    live = [ep for ep in surprises.episodes(root) if ep.get("kind") == "live"]
    nxt = ((live[-1].get("finish") or {}).get("next_action") or {}) if live else {}
    if not isinstance(nxt, dict) or not str(nxt.get("action") or "").strip():
        return []
    revise = f" (revise if: {_flat(nxt['revise_if'], 80)})" if str(nxt.get("revise_if") or "").strip() else ""
    return [(f"from my cycle {str(live[-1].get('ts', ''))[:16]}", _flat(nxt["action"]) + revise)]


def _surprise(root: Path, now: datetime) -> list[tuple[str, str]]:
    """The top open surprise as a replay's probe arm shows the queue (x_probes): never the true one in an arm that
    removed or replaced it."""
    top = x_probes.surprise_queue(root, now)[:1]
    return [(f"origin_ref surprise:{it['id']}", f"expected {_flat(it['expected'], 60)} — observed "
             f"{_flat(it['observed'], 70)}") for it in top]


def _improvement_row(item: dict) -> tuple[str, str]:
    return f"origin_ref improvement:{item['id']}", f"{item['kind']}: {_flat(item['action'])}"


def _gather(root: Path, inbox: list[tuple[str, str]], now: datetime) -> tuple[dict[str, list], list[str]]:
    sources = {"inbox": lambda: _inbox(inbox, now), "commitment": lambda: _commitments(root, now),
               "project": lambda: _projects(root, now), "next action": lambda: _next_action(root),
               "surprise": lambda: _surprise(root, now), "improvement": lambda: improvements.open_items(root)}
    found, errors = {}, []
    for kind in KINDS:
        try:
            found[kind] = sources[kind]()
        except Exception as e:   # one record unreadable: the others still make the slate
            found[kind], _ = [], errors.append(f"{kind}: {type(e).__name__}: {e}"[:200])
    promises = found["commitment"]
    found["operator commitment"] = [(ref, row) for ref, row, operator in promises if operator]
    found["commitment"] = [(ref, row) for ref, row, _ in promises]
    found["leading inbox"] = [(ref, row) for ref, row, leads in found["inbox"] if leads]
    found["inbox"] = [(ref, row) for ref, row, _ in found["inbox"]]
    return found, errors


def gather(root: Path, inbox: list[tuple[str, str]], now: datetime) -> tuple[dict[str, list], list[str]]:
    """Every source's candidates by kind, and the sources that could not be read, said rather than left out."""
    found, errors = _gather(root, inbox, now)
    found["improvement"] = [_improvement_row(it) for it in found["improvement"]]
    return found, errors


def idle(found: dict[str, list], errors: list[str]) -> bool:
    """Nothing for the operator is due: my inbox is empty and no commitment is overdue (both read, not failed)."""
    return not found["inbox"] and not found["commitment"] and not any(
        e.startswith(("inbox:", "commitment:")) for e in errors)


def _idle_improvements(root: Path, items: list[dict], errors: list[str]) -> list[tuple[str, str, str, str]]:
    data, error = learning_progress.load(root)
    if error:
        errors.append(f"learning progress: {error}"[:200])
    regions = data["regions"] if data is not None else {}
    signals = {region: row for region, row in regions.items()
               if region in learning_progress.REGIONS and row["ready"] and row["signal"] != "none"}
    # A stable sort keeps the existing order within a tie and among items without a signal.
    if signals:
        items = sorted(items, key=lambda it: -abs(signals[it["region"]]["slope_per_week"])
                       if it["region"] in signals else float("inf"))
    picked = []
    for it in items[:IDLE_IMPROVEMENTS]:
        region, reason = it["region"], ""
        if row := signals.get(region):
            reason = (f" ({region}: {row['slope_per_week']:+.2f}/week over {row['nights']} battery nights, "
                      f"p = {row['p']:.3g})")
        picked.append(("improvement", *_improvement_row(it), reason))
    return picked


def _pick(
    root: Path, inbox: list[tuple[str, str]], now: datetime,
) -> tuple[list[tuple[str, str, str, str]], list[str], bool]:
    found, errors = _gather(root, inbox, now)
    quiet = idle(found, errors)
    items = found["improvement"]
    first = _idle_improvements(root, items, errors) if quiet else []
    found["improvement"] = [] if quiet else [_improvement_row(it) for it in items]
    lead = found["operator commitment"][:2]
    picked = [("commitment", *item) for item in lead]
    picked += [("inbox", *item) for item in found["leading inbox"]]
    found["commitment"] = [item for item in found["commitment"] if item not in lead]
    # One of each kind before the rest: a row of watcher notices never hides a project at risk or my next action.
    found["inbox"] = [item for item in found["inbox"] if item not in found["leading inbox"]]
    picked += [(kind, *found[kind][0]) for kind in KINDS if found[kind]]
    picked += [(kind, *item) for kind in KINDS for item in found[kind][1:]]
    return (first + [(kind, ref, row, "") for kind, ref, row in picked])[:MAX], errors, quiet


def candidates(root: Path, inbox: list[tuple[str, str]], now: datetime) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Up to MAX (kind, ref, text), in choice order, and any sources that could not be read."""
    picked, errors, _ = _pick(root, inbox, now)
    return [(kind, ref, row + reason) for kind, ref, row, reason in picked], errors


def value_of(root: Path, text: str, now: datetime) -> str:
    """The value the judge gave the newest similar earlier goal it graded for value, or ''."""
    for ep, row in forecast.judged_similar(root, text, now):
        value = row.get("value")
        if type(value) is int:
            return (f" — a similar earlier goal ({str(ep['ts'])[:16]}: {_flat(ep['intent']['goal'], 70)}) was judged "
                    f"value {value}/5")
    return ""


def text(root: Path, inbox: list[tuple[str, str]], now: datetime) -> str:
    """The slate as step 1 of my live prompt shows it, or '' when there is nothing on it."""
    picked, errors, quiet = _pick(root, inbox, now)
    rows = [f"- [{kind}; {ref}] {what}{reason}{value_of(root, what, now)}"
            for kind, ref, what, reason in picked]   # bullets: the numbers below are the steps
    rows += [f"(not read: {e})" for e in errors]
    if not rows:
        return ""
    if quiet and picked and picked[0][0] == "improvement":
        return ("## Candidate goals from my records — idle time\n\nMy inbox is empty and no commitment is overdue: "
                "nothing for the operator is due. My improvement items come first: take one unless a matter below has "
                "something new since my last look (a re-check that finds nothing new is worth nothing). Idle work "
                "sends the operator nothing unless something is due.\n\n" + "\n".join(rows) + "\n\n")
    return ("## Candidate goals from my records (a fixed order, not a ranking: I choose, from these or from any "
            "other source below)\n\n" + "\n".join(rows) + "\n\n")

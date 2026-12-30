"""Summarize interaction log rows without reading storage or running git."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby, pairwise
from statistics import median

EXPECTED_CONFLICTS = {"GET /screen/work", "POST /chat/*/seen", "POST /chat/*/stop"}


def _stats(times: list[int]) -> dict:
    times = sorted(times)
    return {
        "count": len(times),
        "median_ms": median(times) if times else None,
        "p90_ms": times[(9 * len(times) - 1) // 10] if times else None,
        "max_ms": times[-1] if times else None,
    }


def _tap_counts(session: list[dict], missed: Counter, repeated: Counter) -> None:
    pointers = sorted((row for row in session if row["k"] == "pointer"), key=lambda row: row["q"])
    gesture_starts = set()
    for tap, gesture in pairwise(pointers):
        if (tap["srf"] == gesture["srf"] == "mac" and tap["n"] == "tap"
                and gesture["n"] in ("drag", "swipe", "press")):
            start, end = tap.get("f", {}), gesture.get("f", {})
            if all(axis in start and start[axis] == end.get(axis) for axis in ("x", "y")):
                gesture_starts.add(tap["q"])

    taps = []
    next_effect = None
    for row in reversed(sorted(session, key=lambda row: (row["t"], row["q"]))):
        if (row["k"] in ("control", "compose", "voice")
                or (row["k"] == "notice" and row["n"] in ("window", "link"))
                or (row["k"] == "screen" and row.get("f", {}).get("phase") in ("in", "out"))):
            next_effect = row["t"]
        if row["k"] == "pointer" and row["n"] == "tap" and row["q"] not in gesture_starts:
            taps.append(row)
            if next_effect is None or next_effect - row["t"] > 1000:
                missed[row.get("scr", "(unknown screen)")] += 1
    # Merge overlapping windows of three taps into a single burst.
    for (_, screen), group in groupby(reversed(taps), lambda row: (row["srf"], row.get("scr", "(unknown screen)"))):
        times = [row["t"] for row in group]
        end = -1
        for index in range(len(times) - 2):
            if times[index + 2] - times[index] <= 1500:
                if index > end:
                    repeated[screen] += 1
                end = index + 2


def summarize(rows, surface: str | None = None, source_lines: dict | None = None) -> dict:
    """Summarize deduplicated rows. Source lines, if supplied, are keyed by (build, place)."""
    source_lines = source_lines or {}
    sessions = defaultdict(list)
    by_surface = defaultdict(set)
    foreground = Counter()
    visits = Counter()
    screen_times = defaultdict(list)
    control_counts = Counter()
    control_sources = defaultdict(set)
    waits = defaultdict(list)
    late_waits = 0
    requests = []
    failures = Counter()
    conflicts = Counter()
    stalls = []
    for row in rows:
        srf, kind, name = row["srf"], row["k"], row["n"]
        if surface is not None and srf != surface:
            continue
        session = row["s"]
        sessions[session].append(row)
        by_surface[srf].add(session)
        fields, ms = row.get("f", {}), row.get("ms")
        if kind == "session" and name == "background" and ms is not None:
            foreground[srf] += ms
        elif kind == "screen":
            if fields.get("phase") == "in":
                visits[name] += 1
            if fields.get("phase") == "out" and ms is not None:
                screen_times[name].append(ms)
        elif kind == "control":
            title, place = row.get("title"), row.get("at")
            label = title or place or name
            control_counts[label] += 1
            if not title and place and (line := source_lines.get((row.get("b"), place))):
                control_sources[label].add(line)
        elif kind == "wait" and ms is not None:
            if fields.get("late") is True:
                late_waits += 1
            else:
                waits[name].append(ms)
        elif kind == "request":
            status = fields.get("status")
            if status == 409 and name in EXPECTED_CONFLICTS:
                conflicts[name] += 1
            elif fields.get("failed") is True or (type(status) is int and 400 <= status <= 599):
                failures[name] += 1
            if ms is not None:
                requests.append({"name": name, "ms": ms})
        elif kind == "stall" and name == "main" and ms is not None:
            stalls.append(ms)

    missed, repeated, steps = Counter(), Counter(), Counter()
    for session in sessions.values():
        _tap_counts(session, missed, repeated)
        screens = (row["n"] for row in sorted(session, key=lambda row: row["q"])
                   if row["k"] == "screen" and row.get("f", {}).get("phase") == "in")
        steps.update((start, end) for start, end in pairwise(screens) if start != end)

    return {
        "sessions": {"count": len(sessions), "foreground_ms": foreground.total(),
                     "by_surface": {srf: {"count": len(ids), "foreground_ms": foreground[srf]}
                                    for srf, ids in sorted(by_surface.items())}},
        "screens": {name: {"visits": visits[name], "total_ms": sum(screen_times[name]),
                           "median_ms": median(screen_times[name]) if screen_times[name] else None}
                    for name in sorted(visits.keys() | screen_times.keys(), key=lambda n: (-visits[n], n))},
        "controls": [{"label": label, "count": count, "source": sorted(control_sources[label])}
                     for label, count in control_counts.most_common()],
        "waits": {name: _stats(times) for name, times in sorted(waits.items())},
        "late_waits": late_waits,
        "requests": {"slowest": sorted(requests, key=lambda row: (-row["ms"], row["name"]))[:10],
                     "failures": dict(failures.most_common()), "expected_conflicts": dict(conflicts.most_common())},
        "stalls": _stats(stalls),
        "missed_taps": dict(missed.most_common()),
        "repeated_taps": dict(repeated.most_common()),
        "steps": [{"from": start, "to": end, "count": count} for (start, end), count in steps.most_common()],
    }


def _time(ms: int | float | None) -> str:
    if ms is None:
        return "—"
    if ms < 1000:
        return f"{ms:g} ms"
    return f"{ms / 1000:.2f} s"


def _timings(stats: dict) -> str:
    return (f"{stats['count']} recorded, median {_time(stats['median_ms'])}, "
            f"p90 {_time(stats['p90_ms'])}, max {_time(stats['max_ms'])}")


def format_report(report: dict) -> str:
    sessions = report["sessions"]
    conflicts = ", ".join(f"{name}: {count}" for name, count in report["requests"]["expected_conflicts"].items())
    sections = [
        ("Sessions", [f"{sessions['count']} sessions, {_time(sessions['foreground_ms'])} in front"]
         + [f"{srf}: {row['count']} sessions, {_time(row['foreground_ms'])} in front"
            for srf, row in sessions["by_surface"].items()]),
        ("Screens", [f"{name}: {row['visits']} visits, {_time(row['total_ms'])} total, "
                     f"median {_time(row['median_ms'])}" for name, row in report["screens"].items()]),
        ("Most used controls", [f"{row['count']:>5}  {row['label']}"
                                + (f"  ({' | '.join(row['source'])})" if row["source"] else "")
                                for row in report["controls"]]),
        ("Waits", [f"{name}: {_timings(row)}" for name, row in report["waits"].items()]
         + [f"{report['late_waits']} late reply waits omitted"]),
        ("Slowest requests", [f"{row['name']}: {_time(row['ms'])}" for row in report["requests"]["slowest"]]),
        ("Failing requests", [f"{name}: {count}" for name, count in report["requests"]["failures"].items()]),
        ("Expected 409 responses", [conflicts] if conflicts else []),
        ("Main thread stalls", [_timings(report["stalls"])]),
        ("Taps with no recorded effect (opening a menu is one)", [f"{name}: {count}" for name, count in report["missed_taps"].items()]),
        ("Repeated taps", [f"{name}: {count}" for name, count in report["repeated_taps"].items()]),
        ("Screen-to-screen steps", [f"{row['from']} → {row['to']}: {row['count']}" for row in report["steps"]]),
    ]
    return "\n\n".join("\n".join([title, *("  " + item for item in (items or ["None recorded"]))])
                       for title, items in sections)

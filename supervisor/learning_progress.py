"""Measure changes in capability from paired battery scores without exposing probes."""
from __future__ import annotations

import hashlib
import json
import random
from datetime import date, datetime
from statistics import median

from . import battery, metrics

FILE = "self/learning_progress.json"
QUESTION = "paired-advantage-v1"
MIN_NIGHTS = 10   # operator 2026-12-17: a first signal in mid-January rather than March, noisier
PERMUTATIONS = 999
ALPHA = 0.05


def nights(name: str) -> dict[str, list[tuple[date, float]]]:
    """Pair the last scored arms on each date, then give each paired night one observation."""
    arms: dict[tuple[str, date, str], dict[str, dict]] = {}
    for row in battery.results(name):
        region, arm = row.get("category"), row.get("arm")
        if (row.get("status") != "scored" or row.get("version") != battery.VERSION
                or region not in battery.CONTROLLED or arm not in ("instance", "control")):
            continue
        try:   # one malformed row is dropped, never the whole measurement
            day = datetime.fromisoformat(row["at"]).date()
            if battery.headline(row) is None:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        arms.setdefault((region, day, row["item"]), {})[arm] = row
    paired: dict[str, dict[date, list[float]]] = {region: {} for region in battery.CONTROLLED}
    for (region, day, _), pair in arms.items():
        if "instance" in pair and "control" in pair:
            advantage = battery.headline(pair["instance"]) - battery.headline(pair["control"])
            paired[region].setdefault(day, []).append(advantage)
    return {region: [(day, sum(values) / len(values)) for day, values in sorted(by_day.items())]
            for region, by_day in paired.items()}


def _trend(name: str, region: str, window: list[tuple[date, float]]) -> tuple[float, float]:
    """Keep the gaps between nights fixed when testing whether their order matters."""
    days = [(day - window[0][0]).days for day, _ in window]
    values = [value for _, value in window]
    pairs = [(i, j, days[j] - days[i]) for j in range(len(days)) for i in range(j)]

    def slope(values: list[float]) -> float:
        return median((values[j] - values[i]) / gap for i, j, gap in pairs)

    observed = slope(values)
    rng = random.Random(hashlib.sha256(f"{name}:{region}".encode()).digest())
    shuffled = values.copy()
    extreme = 0
    for _ in range(PERMUTATIONS):
        rng.shuffle(shuffled)
        extreme += abs(slope(shuffled)) >= abs(observed)
    return 7 * observed, (1 + extreme) / (1 + PERMUTATIONS)


def progress(name: str) -> dict:
    regions = {}
    for region, history in nights(name).items():
        window = history[-MIN_NIGHTS:]
        ready = len(window) == MIN_NIGHTS
        slope, p, signal = None, None, "none"
        if ready:
            slope, p = _trend(name, region, window)
            if p <= ALPHA and slope:
                signal = "learning" if slope > 0 else "forgetting"
        regions[region] = {"nights": len(window), "ready": ready, "slope_per_week": slope, "p": p, "signal": signal}
    return {"question": QUESTION, "min_nights": MIN_NIGHTS, "version": battery.VERSION, "regions": regions}


def write_file(name: str) -> bool:
    return metrics._write_feedback(name, FILE, json.dumps(progress(name), indent=2) + "\n")


def stats_lines(name: str) -> list[str]:
    lines = ["### Learning progress"]
    for region, row in progress(name)["regions"].items():
        if row["ready"]:
            lines.append(f"- {region}: {row['slope_per_week']:+.2f} points/week over the last {row['nights']} nights "
                         f"(instance − control), p = {row['p']:.3g}: {row['signal']}")
        else:
            lines.append(f"- {region}: {row['nights']} of {MIN_NIGHTS} paired nights — not ranked yet")
    return lines + [""]

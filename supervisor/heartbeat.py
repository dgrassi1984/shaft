"""Finished cycles, token use and plan allowance for the app and web sidebars."""
from __future__ import annotations

from datetime import datetime
from statistics import median

from . import core, metrics, panel, planchannel, usage


def _time(ts) -> datetime | None:
    if not isinstance(ts, str) or "T" not in ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _read_cycles(path) -> list[tuple[float, datetime]]:
    root = path.parent.parent.parent
    cycles = []
    for r in metrics._episode_file_records(root, path.name, strict=True):
        if r.get("kind") == "live" and (end := _time(r.get("ts"))) is not None:
            start = _time(r.get("run_started")) or end
            cycles.append((start.timestamp(), end))
    return cycles


def recent_cycles(name: str, now: datetime) -> dict:
    empty = {"last_cycle": None, "cycles_24h": 0, "interval_s": None}
    until = now.timestamp()
    since = until - 86400
    first_day = datetime.fromtimestamp(since).date().isoformat()
    last = None
    starts = []
    try:
        files = sorted(panel._episode_files(name), reverse=True)
        for path in files:
            if path.stem < first_day and last is not None:
                break
            rows = panel.cached(f"heartbeat-cycles:{path}", [path], lambda: _read_cycles(path))
            for start, end in rows:
                t = end.timestamp()
                if last is None or t > last.timestamp():
                    last = end
                if since <= t <= until:
                    starts.append(start)
    except (OSError, ValueError, core.UnsafePath, SystemExit) as e:
        core.log(f"heartbeat {name}: {type(e).__name__}: {e}")
        return empty
    starts.sort()
    interval = round(median(b - a for a, b in zip(starts, starts[1:]))) if len(starts) >= 2 else None
    return {"last_cycle": last.isoformat(timespec="seconds") if last else None,
            "cycles_24h": len(starts), "interval_s": interval}


def _plan(name: str, plans: dict) -> dict | None:
    try:
        prefix = planchannel.prefix(core.instance_config(name).get("LLM_MODEL", ""))
        if prefix not in usage.REPORTING_PLANS:
            return None
        if prefix not in plans:
            plans[prefix] = None  # Cache missing and failed reports for this poll too.
            allowance = usage.plan_allowance(prefix)
            if not (allowance.get("error") or allowance.get("note")) and allowance["windows"]:
                # Exclude clock-dependent fields so they do not churn the heartbeat ETag.
                keys = ("name", "window_mins", "used_percent", "resets_at")
                plans[prefix] = {"provider": allowance["provider"],
                                 "windows": [{key: w[key] for key in keys} for w in allowance["windows"]]}
        return plans[prefix]
    except (Exception, SystemExit) as e:
        core.log(f"heartbeat {name}: {type(e).__name__}: {e}")
        return None


def summary(names: list[str], now: datetime | None = None) -> dict:
    now = (now or datetime.now()).astimezone()
    totals = usage.rolling(names, now.replace(tzinfo=None)) if names else {}
    plans = {}
    return {"instances": [{"name": n, **recent_cycles(n, now), **totals[n], "plan": _plan(n, plans)} for n in names]}


SOURCE_WORDS = {"conversation": "in conversations", "autonomous": "autonomous", "unattributed": "not attributed"}


def source_line(window: dict) -> str:
    """"24 h: 11M in conversations · 115M autonomous": a rolling window's tokens (read + written) by whom they
    served; "" when the server sent no split or the window is empty."""
    parts = [f"{tokens(s['input_tokens'] + s['output_tokens'])} {SOURCE_WORDS[s['source']]}"
             for s in window.get("sources") or [] if s["input_tokens"] + s["output_tokens"]]
    span = {1: "1 h", 24: "24 h", 168: "7 days"}.get(window["hours"], f"{window['hours']} h")
    return f"{span}: " + " · ".join(parts) if parts else ""


def tokens(n: int, *, decimal_below: int = 10) -> str:
    if n < 1000:
        return str(n)
    size = 1000
    for unit in ("k", "M", "B"):
        # Round half up. Promote a rounded thousand and omit a zero decimal.
        decimals = n < decimal_below * size
        scale = 10 if decimals else 1
        rounded = (n * scale + size // 2) // size
        if rounded < 1000 * scale or unit == "B":
            whole, fraction = divmod(rounded, scale)
            return f"{whole}.{fraction}{unit}" if fraction else f"{whole}{unit}"
        size *= 1000

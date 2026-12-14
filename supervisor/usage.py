"""What an instance's model consumed, and how much of its provider's allowance is left: the instance's Usage pane
(GET /app/v1/usage/<n>) and the web settings page.

Consumption comes from the instance's own rows in cloud_usage.jsonl (every call its model made through the broker,
billed under the instance's name; trials, battery and bake-off runs are billed under other names and stay out). The
ledger is large (~120k rows) and only grows, so it is folded once into per (instance, hour, model) totals and then only
the bytes appended since are read, the way ledger.spend reads it.

Tokens: `input` is the whole prompt a call sent and `cached` the part of it read from the provider's cache. Claude API
rows keep the uncached remainder in input_tokens and the cache apart (cloudllm.billed), so their prompt is the sum
(cloudllm.prompt_size); every other row's input_tokens is already the whole prompt.

Money: `usd` sums what was billed (OpenRouter's own cost, Claude API prices). Plan models (Codex, Claude, Grok,
Antigravity plans) bill nothing per call: their rows carry no usd, and Claude and Antigravity plan rows carry
`api_equivalent_usd`, what the same tokens would cost on the API — shown as such, never as money spent.

Allowance: the Codex and Claude plans report how much of each window (5 hours, a week) is used; the runner saves the
last report (planchannel.save_rate), so a plan no instance used lately shows its last report and when. An OpenRouter
key reports its credit limit and what it has used (cached a few minutes). The other providers report none.
`allowance` is the instance's own provider; `allowances` adds every other offered plan that reports one, so the
operator can weigh a switch of backend.

Source: every count is also split by whom the calls served (`sources`): "conversation" (replies to the operator: app
and web chat, voice, a terminal talk) or "autonomous" (the instance's own runs: cycles, sleep, write-ups). The broker
writes it on each row (Broker.usage_source). A row without it (written before rows carried it) takes the kind of the
instance's run that was going on at its time (served/<name>.runs.jsonl); a row no run covers, or covered by a
conversation and an autonomous run at once, is "unattributed" — never guessed.
"""
from __future__ import annotations

import bisect
import http.client
import json
import math
import os
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

from . import core, planchannel, served
from .jsonl import jsonl_lines

LEDGER = "cloud_usage.jsonl"       # in core.SUP_DIR, read when asked (tests point SUP_DIR elsewhere)
PERIODS = (("today", 1), ("7 days", 7), ("30 days", 30))
COUNTS = ("calls", "errors", "input_tokens", "cached_tokens", "output_tokens", "usd", "priced_calls", "plan_calls",
          "unpriced_calls", "api_equivalent_usd", "api_equivalent_calls", "seconds", "timed_calls")
TOKEN_COUNTS = ("input_tokens", "cached_tokens", "output_tokens")
WINDOW_NAMES = {300: "5 hours", 1440: "day", 10080: "week"}
SOURCES = ("conversation", "autonomous", "unattributed")
CONVERSATION_KINDS = ("talk", "api")    # run kinds that reply to the operator (Broker.usage_source)
KEY_API = "https://openrouter.ai/api/v1/key"
KEY_TTL_S = 300

_lock = threading.Lock()
_fold: dict = {}


def _prompt(r: dict) -> tuple[int, int]:
    """(whole prompt, cached part) of a ledger row."""
    n = lambda k: r.get(k) if isinstance(r.get(k), int) and r.get(k) > 0 else 0
    if "cache_write_5m_tokens" in r or "cache_write_1h_tokens" in r:     # Claude API: input is the uncached rest
        return (n("input_tokens") + n("cache_read_tokens") + n("cache_write_5m_tokens") + n("cache_write_1h_tokens"),
                n("cache_read_tokens"))
    return n("input_tokens"), n("cached_input_tokens") or n("cache_read_tokens")


def _add(totals: dict, r: dict, prompt: int, cached: int, out: int) -> None:
    # Late usage books tokens for a call already counted. Zero-token rows do not count as calls.
    call = r.get("stop_reason") != "late_usage" and bool(prompt or out)
    if call:
        totals["calls"] += 1
        seconds = r.get("seconds")
        if type(seconds) in (int, float) and math.isfinite(seconds):
            totals["seconds"] += seconds
            totals["timed_calls"] += 1
    if r.get("error"):
        totals["errors"] += 1
    totals["input_tokens"] += prompt
    totals["cached_tokens"] += cached
    totals["output_tokens"] += out
    usd = r.get("usd")
    if isinstance(usd, (int, float)) and not isinstance(usd, bool):
        totals["usd"] += usd
        totals["priced_calls"] += call
    elif call:
        # A plan call bills nothing per call (a plan model's fallback to the cloud is priced, above); anything else
        # without a price (a self-hosted model) is said as such.
        totals["plan_calls" if planchannel.prefix(r["model"]) else "unpriced_calls"] += 1
    eq = r.get("api_equivalent_usd")
    if isinstance(eq, (int, float)) and not isinstance(eq, bool):
        totals["api_equivalent_usd"] += eq
        totals["api_equivalent_calls"] += call


def _blank() -> dict:
    return {k: 0 for k in COUNTS} | {"usd": 0.0, "api_equivalent_usd": 0.0, "seconds": 0.0}


def _local(ts) -> str:
    """A run record's time as the ledger writes its own: local wall time to the second, no offset."""
    at = datetime.fromisoformat(ts)
    return (at.astimezone().replace(tzinfo=None) if at.tzinfo else at).isoformat(timespec="seconds")


class _Runs:
    """Which kind of run each instance had going at a time, from its served run record, read once per fold and only
    when a row does not say its source."""

    def __init__(self, base=None):
        self.base, self.timelines = base, {}

    def source(self, who: str, ts: str) -> str:
        if who not in self.timelines:
            self.timelines[who] = self._timeline(who)
        points, kinds = self.timelines[who]
        i = bisect.bisect_right(points, ts) - 1
        return kinds[i] if i >= 0 else "unattributed"

    def _timeline(self, who: str) -> tuple[list[str], list[str]]:
        """Sorted change points and the source from each one on: [start, end] of every run, both seconds included."""
        path = served._dir(self.base) / f"{who}.runs.jsonl"
        opened, spans = {}, []
        try:
            text = path.read_text(errors="replace")
        except OSError:          # no record (an instance from before it, or a name that is no instance): nothing known
            return [], []
        for line in jsonl_lines(text):
            try:
                r = json.loads(line)
                key, at = (r["run"], r["kind"]), _local(r["ts"])
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            if r.get("event") == "start":
                kind = key[1]
                # A start with no end before the next start of its kind ended unrecorded (a crashed broker): it is
                # known to have lasted only until then, never "until now".
                for other in [k for k in opened if k[1] == kind and k != key]:
                    for start in opened.pop(other):
                        spans.append((start, at, kind))
                opened.setdefault(key, []).append(at)
            elif r.get("event") == "end":
                if opened.get(key):
                    spans.append((opened[key].pop(0), at, key[1]))
                    if not opened[key]:
                        del opened[key]
                else:                    # its start was never written: the run's own id is when it began
                    try:
                        start = _local(key[0])
                    except (ValueError, TypeError, OverflowError):
                        continue
                    if start <= at:
                        spans.append((start, at, key[1]))
        spans += [(start, "9999", kind) for (_, kind), starts in opened.items() for start in starts]   # still going
        edges = []
        for start, end, kind in spans:
            after = end if end == "9999" else (datetime.fromisoformat(end) + timedelta(seconds=1)).isoformat()
            edges += [(start, 1, kind in CONVERSATION_KINDS), (after, -1, kind in CONVERSATION_KINDS)]
        edges.sort()
        points, kinds, talking, own = [], [], 0, 0
        for at, step, talk in edges:
            if talk:
                talking += step
            else:
                own += step
            source = ("unattributed" if talking and own else "conversation" if talking else "autonomous" if own
                      else "unattributed")
            if points and points[-1] == at:
                kinds[-1] = source
            else:
                points.append(at)
                kinds.append(source)
        return points, kinds


def _source(r: dict, who: str, ts: str, runs: _Runs | None) -> str:
    said = r.get("source")
    if said in ("conversation", "autonomous"):
        return said
    return runs.source(who, ts[:19]) if runs is not None else "unattributed"


def _book(buckets: dict | None, minutes: dict, cutoff: str, r: dict, runs: _Runs | None = None) -> bool:
    ts, who, model = r.get("ts"), r.get("instance"), r.get("model")
    if not (isinstance(ts, str) and isinstance(who, str) and isinstance(model, str)):
        return False
    prompt, cached = _prompt(r)
    out = r.get("output_tokens") if isinstance(r.get("output_tokens"), int) else 0
    source = _source(r, who, ts, runs)
    if buckets is not None:
        _add(buckets.setdefault((who, ts[:13], model, source), _blank()), r, prompt, cached, out)
    minute = ts[:16]
    if len(minute) == 16 and minute >= cutoff and (prompt or cached or out):
        counts = minutes.setdefault((who, minute, source), [0, 0, 0])
        counts[0] += prompt
        counts[1] += cached
        counts[2] += out
    return True


def buckets(path=None) -> tuple[dict, int]:
    """{(instance, hour, model, source): totals} over the whole ledger, and how many lines could not be read. Only what was
    appended since the last call is read; a replaced or shrunk file (`shaft delete` rewrites it) is read again."""
    hourly, _, bad = _read_fold(path, datetime.now(), hourly=True)
    return hourly, bad


def _read_fold(path, now: datetime, *, hourly: bool) -> tuple[dict, dict, int]:
    path = path or core.SUP_DIR / LEDGER
    key = str(path)
    cutoff = (now - timedelta(days=8)).isoformat(timespec="minutes")
    with _lock:
        try:
            f = open(path, "rb")
        except FileNotFoundError:
            _fold.pop(key, None)
            return {}, {}, 0
        with f:
            st = os.fstat(f.fileno())
            c = _fold.get(key)
            if (not c or c["id"] != (st.st_dev, st.st_ino) or st.st_size < c["size"]
                    or (st.st_size == c["size"] and st.st_mtime_ns != c["mtime"])):
                c = {"id": (st.st_dev, st.st_ino), "offset": 0, "buckets": {}, "minutes": {}, "bad": 0,
                     "cutoff": cutoff}
            if cutoff > c["cutoff"]:
                c["minutes"] = {k: v for k, v in c["minutes"].items() if k[1] >= cutoff}
                c["cutoff"] = cutoff
            runs = _Runs(Path(path).parent)    # the served record sits beside the ledger, in the supervisor folder
            f.seek(c["offset"])
            data = f.read(max(st.st_size - c["offset"], 0))
            done = data.rfind(b"\n") + 1               # whole lines: the rest is a line still being written
            for line in jsonl_lines(data[:done].decode("utf-8", "replace")):
                try:
                    row = json.loads(line)
                except ValueError:
                    c["bad"] += 1
                    continue
                if not isinstance(row, dict) or not _book(c["buckets"], c["minutes"], c["cutoff"], row, runs):
                    c["bad"] += 1
            c.update(offset=c["offset"] + done, size=st.st_size, mtime=st.st_mtime_ns)
            _fold[key] = c
            out = {k: dict(v) for k, v in c["buckets"].items()} if hourly else None
            recent = {k: list(v) for k, v in c["minutes"].items()} if not hourly else {}
            for line in jsonl_lines(data[done:].decode("utf-8", "replace")):   # counted now, kept nowhere
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    _book(out, recent, cutoff, row, runs)
            return out if out is not None else {}, recent, c["bad"]


def rolling(names: list[str], now: datetime, path=None) -> dict:
    """Rolling token totals at local-wall-minute precision, and 24 local hour labels through the current hour."""
    _, minutes, _ = _read_fold(path, now, hourly=False)
    end = now.isoformat(timespec="minutes")
    windows = {h: (now - timedelta(hours=h)).isoformat(timespec="minutes") for h in (1, 24, 168)}
    hour_labels = [(now - timedelta(hours=i)).isoformat(timespec="hours") for i in range(23, -1, -1)]
    totals = {n: {h: dict.fromkeys(TOKEN_COUNTS, 0) for h in windows} for n in names}
    split = {n: {h: {} for h in windows} for n in names}
    hourly = {n: {h: {"input_tokens": 0, "output_tokens": 0} for h in hour_labels} for n in names}
    for (name, minute, source), (prompt, cached, out) in minutes.items():
        if name not in totals or minute > end:
            continue
        for hours, start in windows.items():
            if minute >= start:
                for counts in (totals[name][hours], split[name][hours].setdefault(source, dict.fromkeys(TOKEN_COUNTS, 0))):
                    counts["input_tokens"] += prompt
                    counts["cached_tokens"] += cached
                    counts["output_tokens"] += out
        if minute[:13] in hourly[name]:
            counts = hourly[name][minute[:13]]
            counts["input_tokens"] += prompt
            counts["output_tokens"] += out
    return {n: {"windows": [{"hours": h, **counts,
                             "sources": [{"source": s, **split[n][h][s]} for s in SOURCES if s in split[n][h]]}
                            for h, counts in totals[n].items()],
                "hourly": [{"hour": h, **counts} for h, counts in hourly[n].items()]} for n in names}


def periods(instance: str, today: date | None = None, path=None) -> tuple[list[dict], int]:
    """Today, the last 7 and the last 30 days (today included) of the instance's own calls: totals, and the same per
    model (busiest first) when the period saw more than one."""
    today = today or date.today()
    folded, bad = buckets(path)
    return _periods(_daily(folded, instance, today)), bad


def _merge(total: dict, counts: dict) -> None:
    for k in COUNTS:
        total[k] += counts[k]


def _daily(folded: dict, instance: str, today: date) -> dict:
    days = {(today - timedelta(days=i)).isoformat(): {} for i in range(29, -1, -1)}
    for (who, hour, model, source), counts in folded.items():
        if who == instance and hour[:10] in days:
            _merge(days[hour[:10]].setdefault((model, source), _blank()), counts)
    return days


def _periods(daily: dict) -> list[dict]:
    out = []
    for label, days in PERIODS:
        dates = list(daily)[-days:]
        models = {}
        for day in dates:
            for key, counts in daily[day].items():
                _merge(models.setdefault(key, _blank()), counts)
        total = _bucket_total(models)
        if len(total["models"]) == 1:
            total["models"] = []
        out.append({"label": label, "days": days, "since": dates[0], **total})
    return out


def _bucket_total(cells: dict) -> dict:
    """Totals of {(model, source): counts}, per model (busiest first) and per source (in SOURCES order)."""
    total, models, sources = _blank(), {}, {}
    for (model, source), counts in cells.items():
        _merge(total, counts)
        _merge(models.setdefault(model, _blank()), counts)
        _merge(sources.setdefault(source, _blank()), counts)
    order = sorted(models, key=lambda m: (-(models[m]["input_tokens"] + models[m]["output_tokens"]), m))
    return {**_rounded(total), "models": [{"model": model, **_rounded(models[model])} for model in order],
            "sources": [{"source": s, **_rounded(sources[s])} for s in SOURCES if s in sources]}


def _rounded(t: dict) -> dict:
    return {**t, "usd": round(t["usd"], 6), "api_equivalent_usd": round(t["api_equivalent_usd"], 6),
            "seconds": round(t["seconds"], 3)}


# -- the provider's allowance ------------------------------------------------------------------------------------------
def _windows(rate: dict, now: float | None = None) -> list[dict]:
    """A saved plan rate as windows, shortest first. Rates saved before windows were kept have the weekly one only."""
    now = time.time() if now is None else now
    raw = rate.get("windows")
    if not isinstance(raw, list):
        raw = [{"used_percent": rate.get("used_percent"), "window_mins": rate.get("window_mins"),
                "resets_at": rate.get("resets_at")}]
    out = []
    for w in raw:
        if not isinstance(w, dict) or not isinstance(w.get("used_percent"), (int, float)):
            continue
        mins = w.get("window_mins")
        reset = w.get("resets_at")
        reset = reset if isinstance(reset, (int, float)) and not isinstance(reset, bool) else None
        # A window past its reset says nothing about now: the next report comes with the plan's next reply.
        expired = reset is not None and reset <= now
        elapsed = (max(0.0, 100 * (1 - (reset - now) / (mins * 60)))
                   if not expired and reset is not None and type(mins) is int and mins > 0 else None)
        out.append({"name": WINDOW_NAMES.get(mins) or w.get("name") or (f"{mins} minutes" if mins else "window"),
                    "window_mins": mins if isinstance(mins, int) else None,
                    "used_percent": w["used_percent"], "resets_at": reset, "expired": expired,
                    "elapsed_percent": elapsed})
    return sorted(out, key=lambda w: (w["window_mins"] is None, w["window_mins"] or 0))


def plan_allowance(prefix: str) -> dict:
    from . import planchannel
    label = planchannel.label(prefix + "/")
    if prefix not in ("codex", "claudecode"):
        return {"kind": "plan", "provider": label, "windows": [],
                "note": f"The {label} plan reports no allowance to SHAFT."}
    live = planchannel.rate_limit(prefix)
    path = core.SUP_DIR / f"{prefix}_rate.json"
    rate, as_of = live, time.time() if live is not None else None
    if rate is None:
        try:
            rate, as_of = json.loads(path.read_text()), path.stat().st_mtime
        except FileNotFoundError:
            rate = None
        except (OSError, ValueError) as e:
            return {"kind": "plan", "provider": label, "windows": [],
                    "error": f"{path.name} could not be read: {type(e).__name__}: {e}"}
    if not isinstance(rate, dict):
        return {"kind": "plan", "provider": label, "windows": [],
                "note": f"No {label} plan report yet: it comes with the plan's first reply."}
    return {"kind": "plan", "provider": label, "windows": _windows(rate), "as_of": as_of}


_key_cache: dict = {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def openrouter_allowance(now: float | None = None) -> dict:
    """The OpenRouter key's credit limit and use (GET /api/v1/key), asked at most every KEY_TTL_S."""
    now = time.monotonic() if now is None else now
    hit = _key_cache.get("answer")
    if hit and now - hit[0] < KEY_TTL_S:
        return hit[1]
    key = core.secrets_env().get("OPENROUTER_API_KEY", "")
    if not key:
        answer = {"kind": "credit", "provider": "OpenRouter", "error": "no OPENROUTER_API_KEY in the supervisor's .env"}
    else:
        try:
            req = urllib.request.Request(KEY_API, headers={"Authorization": f"Bearer {key}"})
            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(req, timeout=8) as r:
                body = json.loads(r.read())
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, dict):
                raise ValueError("expected an object in OpenRouter response data")
            num = lambda k: data.get(k) if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool) \
                else None
            answer = {"kind": "credit", "provider": "OpenRouter", "limit_usd": num("limit"),
                      "remaining_usd": num("limit_remaining"), "used_usd": num("usage"),
                      "used_today_usd": num("usage_daily"), "used_week_usd": num("usage_weekly"),
                      "used_month_usd": num("usage_monthly"),
                      "limit_reset": data.get("limit_reset") if isinstance(data.get("limit_reset"), str) else None,
                      "as_of": time.time()}
        except (http.client.HTTPException, OSError, ValueError) as e:
            error = f"OpenRouter did not say: {type(e).__name__}: {e}".replace(key, "…")
            answer = {"kind": "credit", "provider": "OpenRouter",
                      "error": error}
    _key_cache["answer"] = (now, answer)
    return answer


def allowance(model: str) -> dict | None:
    """What the provider of `model` reports about what is left; None for a provider that reports nothing (the Claude
    API, self-hosted and local models)."""
    from . import planchannel
    if prefix := planchannel.prefix(model):
        return plan_allowance(prefix)
    if model.startswith("openrouter/"):
        return openrouter_allowance()
    return None


# The plans that report an allowance: the instance's own comes first, the others follow so the operator can weigh a
# switch of backend (a plan is shared by every instance on it, and by the operator's own use of it).
REPORTING_PLANS = ("codex", "claudecode")


def allowances(model: str, own_allowance: dict | None) -> list[dict]:
    """The allowance of the instance's provider (`own_allowance`, in_use) and of every other offered plan that reports
    one."""
    from . import planchannel
    own = planchannel.prefix(model)
    out = []
    if (a := own_allowance) is not None:
        out.append({**a, "backend": own or "openrouter", "in_use": True})
    offered = {planchannel.prefix(m) for m in planchannel.models(refresh=False)}
    for prefix in REPORTING_PLANS:
        if prefix != own and prefix in offered:
            out.append({**plan_allowance(prefix), "backend": prefix, "in_use": False})
    return out


def summary(instance: str, cfg: dict | None = None, today: date | None = None, now: datetime | None = None) -> dict:
    """Instance totals and provider allowance. Use local dates and hour labels for the ledger buckets."""
    from . import cloudllm
    cfg = core.instance_config(instance) if cfg is None else cfg
    model = cfg.get("LLM_MODEL", "")
    now = datetime.now().astimezone() if now is None else now.astimezone()
    folded, bad = buckets()
    daily = _daily(folded, instance, today or now.date())
    # Ledger timestamps use local wall time, so each hour label appears once even across a clock change.
    wall = now.replace(tzinfo=None)
    hourly = {(wall - timedelta(hours=i)).isoformat(timespec="hours"): {} for i in range(23, -1, -1)}
    for (who, hour, name, source), counts in folded.items():
        if who == instance and hour in hourly:
            hourly[hour][(name, source)] = counts
    cap = {"daily_usd": cloudllm.daily_cap(instance), "spent_today_usd": None}
    try:
        cap["spent_today_usd"] = round(cloudllm.spent_today(instance), 6)
    except (ValueError, KeyError) as e:
        cap["error"] = f"{type(e).__name__}: {e}"
    own = allowance(model)
    return {"instance": instance, "model": model, "periods": _periods(daily), "allowance": own,
            "allowances": allowances(model, own),
            "daily": [{"date": day, **_bucket_total(models)} for day, models in daily.items()],
            "hourly": [{"hour": hour, **_bucket_total(models)} for hour, models in hourly.items()],
            "cap": cap,
            "unreadable_rows": bad, "generated_at": now.isoformat(timespec="seconds")}


# -- words for the web page (the apps format the same JSON themselves) --------------------------------------------------
def tokens(n: int) -> str:
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= size:
            return f"{n / size:.1f}{unit}".replace(".0", "")
    return str(n)


def dollars(usd: float) -> str:
    """$0.75; a few calls of a cheap model are "<$0.01", never "$0.00"."""
    return "<$0.01" if 0 < usd < 0.005 else f"${usd:.2f}"


def cost(p: dict) -> str:
    """What a period cost: money billed, plan calls (and what they would have cost on the API, where the plan says),
    and calls with no price at all."""
    parts = []
    if p["priced_calls"]:
        parts.append(dollars(p["usd"]))
    if p["plan_calls"]:
        n = p["plan_calls"]
        parts.append(f"{n:,} plan call{'s' * (n != 1)}, not billed"
                     + (f" ({dollars(p['api_equivalent_usd'])} at API prices)" if p["api_equivalent_calls"] else ""))
    if p["unpriced_calls"]:
        n = p["unpriced_calls"]
        parts.append(f"{n:,} call{'s' * (n != 1)} with no price")
    return " · ".join(parts) or "$0.00"


def window_text(w: dict, now: float | None = None) -> str:
    reset = w["resets_at"]
    if w["expired"]:
        when = datetime.fromtimestamp(reset).strftime("%a %d %b %H:%M")
        return f"Last report {w['used_percent']:g}%: reset at {when}, no report since"
    if reset is None:
        return "Reset time unavailable"
    when = datetime.fromtimestamp(reset).strftime("%a %H:%M")
    now = time.time() if now is None else now
    days, minutes = divmod(max(0, math.ceil((reset - now) / 60)), 1440)
    hours, minutes = divmod(minutes, 60)
    # As the apps write it (UsageDashboard.remaining): days and hours, hours and minutes, or minutes.
    if days:
        remaining = f"{days} day{'s' * (days != 1)}" + (f" {hours} h" if hours else "")
    else:
        remaining = (f"{hours} h" + (f" {minutes} min" if minutes else "")) if hours else f"{minutes} min"
    return f"Resets in {remaining} · {when}"

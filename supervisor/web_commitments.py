"""The web UI's per-instance Commitments page: scheduled jobs and open promises."""
from __future__ import annotations

from datetime import datetime

from .web_pages import Html, h, join
from .web_views import instance_frame, lines, section, table

_STATE_TONE = {"ok": "good", "running": "good", "resuming": "warn", "failing": "bad", "off": "dim", "not run yet": "dim"}


def load(name: str) -> dict:
    """Read an instance's scheduled jobs and open promises. An error on one side stays on that side."""
    from . import commitments, jobs, metrics, thread_groups, work_groups
    try:
        out = jobs.listing(name)
        out["jobs_error"] = ""
    except (Exception, SystemExit) as e:
        out = {"jobs": [], "not_run": [], "changing": [], "jobs_off": False,
               "jobs_error": f"{type(e).__name__}: {e}"}
    out["commitments_error"] = ""
    with metrics.shared_episodes(full=True):
        try:
            ledger = commitments.ledger(name, datetime.now())
        except (Exception, SystemExit) as e:
            ledger, out["commitments_error"] = {}, f"{type(e).__name__}: {e}"
    items = sorted((it for it in ledger.values() if it["status"] in ("open", "overdue")),
                   key=lambda it: (it["status"] != "overdue", commitments._at(it["due"]) or datetime.max, it["id"]))
    linked = work_groups.resolve(name, {**{"job:" + j["plugin"]: j for j in out["jobs"]},
                                        **{"promise:" + it["id"]: it for it in items}})
    out["groups"] = thread_groups.groups(name)
    for job in out["jobs"]:
        job.update(work_groups.fields(linked["job:" + job["plugin"]]))
    out["commitments"] = [{**{key: it[key] for key in ("id", "promise", "status", "made_to", "criterion")},
                           **work_groups.fields(linked["promise:" + it["id"]]),
                           "due": it["due"], "self": it["made_to"] in ("self", "own", name)}
                          for it in items]
    return out


def frequency(minutes: int) -> str:
    """How often a job runs, in words: "every 10 min", "every hour", "every 6 h", "daily", "every 3 days", "weekly"."""
    day = 24 * 60
    if minutes <= 0:
        return "continuously"
    if minutes % (7 * day) == 0:
        weeks = minutes // (7 * day)
        return "weekly" if weeks == 1 else f"every {weeks} weeks"
    if minutes % day == 0:
        days = minutes // day
        return "daily" if days == 1 else f"every {days} days"
    if minutes % 60 == 0:
        hours = minutes // 60
        return "every hour" if hours == 1 else f"every {hours} h"
    return f"every {minutes} min"


def _fmt_time(value: str | None) -> Html:
    if not value:
        return Html('<span class="dim">—</span>')
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return h("{v}", v=value)
    shown = value if len(value) == 10 else value[:16].replace("T", " ")
    return h('<time datetime="{iso}">{shown}</time>', iso=value, shown=shown)


def _run_line(run: dict) -> Html:
    parts: list[Html | str] = [_fmt_time(run.get("at")), run.get("outcome") or "?"]
    seconds = run.get("seconds")
    if isinstance(seconds, (int, float)):
        parts.append(f"{seconds:.1f} s")
    if run.get("delivered"):
        parts.append("sent a message")
    if run.get("woke"):
        parts.append("asked to wake it")
    published = run.get("published") or []
    if published:
        parts.append("updated " + ", ".join(str(p) for p in published))
    line = join(parts, " · ")
    if run.get("error"):
        line = join([line, " — ", run["error"]])
    if run.get("outcome") in ("failed", "refused"):
        return h('<span class="bad">{line}</span>', line=line)
    return line


def _job_row(job: dict) -> tuple[list[Html | str], str]:
    every = int(job.get("every_minutes") or 0)
    now_every = int(job.get("now_every_minutes") or every)
    fails = int(job.get("fails") or 0)
    state = str(job.get("state") or "")
    tags = [tag for on, tag in ((job.get("can_wake"), "can wake"), (job.get("long"), "long")) if on]
    if job.get("publishes"):
        tags.append("publishes " + ", ".join(str(p) for p in job["publishes"]))
    job_parts: list[Html] = [h("<strong>{p}</strong>{tags}", p=job.get("plugin") or "",
                               tags=h(' <span class="dim">· {t}</span>', t=" · ".join(tags)) if tags else Html(""))]
    if job.get("group"):
        job_parts.append(h('<p class="dim">{g}</p>', g=job["group"]["name"]))
    if job.get("description"):
        job_parts.append(h('<p class="wrap dim">{d}</p>', d=job["description"]))
    runs = job.get("runs") or []
    recent = job.get("recent") or {}
    if runs:
        rec_runs, rec_failed = int(recent.get("runs") or 0), int(recent.get("failed") or 0)
        extra = ""
        if rec_runs > 0:
            extra = f" · {rec_failed} of {rec_runs} failed" if rec_failed else f" · last {rec_runs} ok"
        job_parts.append(h('<details class="tech"><summary>Recent runs ({n}{extra})</summary>{items}</details>',
                           n=len(runs), extra=extra, items=lines((_run_line(r) for r in runs), cls="lines wrap")))
    job_cell = h("<div>{parts}</div>", parts=join(job_parts))

    freq_parts: list[Html] = [h("<span>{f}</span>", f=frequency(every))]
    if fails > 0 and now_every != every:
        freq_parts.append(h('<div class="bad">now {f}</div>', f=frequency(now_every)))
    freq_cell = h("<div>{parts}</div>", parts=join(freq_parts))

    last_parts: list[Html] = []
    if job.get("running_since"):
        last_parts.append(h("<span>running since {t}</span>", t=_fmt_time(job["running_since"])))
    else:
        last_parts.append(_fmt_time(job.get("last_run")))
    if fails > 0 and job.get("last_ok"):
        last_parts.append(h('<div class="dim">last ok {t}</div>', t=_fmt_time(job["last_ok"])))
    last_cell = h("<div>{parts}</div>", parts=join(last_parts))

    next_cell = (Html('<span class="dim">—</span>') if state == "off" else
                 Html("<span>resumes at the next check</span>") if state == "resuming" else
                 _fmt_time(job.get("next_run")))

    state_parts: list[Html] = [h('<span class="badge {tone}">{s}</span>',
                                 tone=_STATE_TONE.get(state, "dim"), s=state or "unknown")]
    if fails > 0:
        trouble = "1 failure" if fails == 1 else f"{fails} failures in a row"
        if now_every != every:
            trouble += f" · back-off {frequency(now_every)}"
        state_parts.append(h('<div class="bad">{t}</div>', t=trouble))
    if job.get("last_error"):
        state_parts.append(h('<details class="tech"><summary>Last error</summary>'
                             '<pre class="wrap">{err}</pre></details>', err=job["last_error"]))
    state_cell = h("<div>{parts}</div>", parts=join(state_parts))
    return ([job_cell, freq_cell, last_cell, next_cell, state_cell], "failing" if state == "failing" else "")


def _promise_row(item: dict) -> tuple[list[Html | str], str]:
    overdue = item.get("status") == "overdue"
    due = _fmt_time(item.get("due"))
    due_cell = (h('<div><span class="badge bad">overdue</span> <span class="bad">{d}</span></div>', d=due)
                if overdue else h('<div><span class="badge dim">due</span> {d}</div>', d=due))
    made_to = str(item.get("made_to") or "")
    if item.get("self"):
        to_cell = Html('<span class="dim">to itself</span>')
    elif made_to == "operator":
        to_cell = Html("to you")
    else:
        to_cell = h("to {who}", who=made_to or "?")
    promise = h('<span class="wrap">{p}</span>', p=item.get("promise") or "")
    if item.get("group"):
        promise = join([promise, h('<div class="dim">{g}</div>', g=item["group"]["name"])])
    return ([promise,
             due_cell,
             to_cell,
             h('<span class="wrap dim">{c}</span>', c=item.get("criterion") or "")],
            "overdue" if overdue else "")


def _notices(data: dict) -> list[Html]:
    out: list[Html] = []
    if data.get("jobs_error"):
        out.append(h('<span class="bad">Could not read scheduled jobs: {e}</span>', e=data["jobs_error"]))
    if data.get("commitments_error"):
        out.append(h('<span class="bad">Could not read promises: {e}</span>', e=data["commitments_error"]))
    if data.get("jobs_off"):
        out.append(Html('<span class="warn">Scheduled jobs are switched off: none of them runs.</span>'))
    for problem in data.get("not_run") or []:
        out.append(h('<span class="warn">{p}</span>', p=problem))
    for plugin in data.get("changing") or []:
        out.append(h('<span class="dim">{p} is being changed (not committed yet): '
                     'it runs again once committed.</span>', p=plugin))
    return out


def page(name: str, data: dict, names: list[str], csrf: str) -> Html:
    """The per-instance Commitments page: notices, Recurring jobs, and open Promises."""
    parts: list[Html] = []
    notices = _notices(data)
    if notices:
        parts.append(section("Notices", lines(notices, cls="lines wrap")))

    jobs = sorted(data.get("jobs") or [],
                  key=lambda j: (j.get("state") != "failing", int(j.get("every_minutes") or 0), j.get("plugin") or ""))
    if jobs:
        recurring = table(["Job", "Frequency", "Last run", "Next run", "State"], [_job_row(j) for j in jobs])
    elif data.get("jobs_error"):
        recurring = Html('<p class="bad">Could not read scheduled jobs.</p>')
    else:
        recurring = Html('<p class="dim">No scheduled jobs.</p>')
    parts.append(section("Recurring", recurring))

    promises = data.get("commitments") or []
    if promises:
        promises_body = table(["Promise", "Due", "To", "Criterion"], [_promise_row(p) for p in promises])
    elif data.get("commitments_error"):
        promises_body = Html('<p class="bad">Could not read promises.</p>')
    else:
        promises_body = Html('<p class="dim">No open promises.</p>')
    parts.append(section("Promises", promises_body))

    return instance_frame(name, "commitments", "Commitments", join(parts), names, csrf)

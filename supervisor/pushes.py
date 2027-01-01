"""Operator pushes (#140), measured separately from value and operator reactions."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from bisect import bisect_left
from datetime import datetime, timedelta
from pathlib import Path

from . import core

PUSH_BUDGET, _ = core.knob(
    "SHAFT_PUSH_BUDGET", "6", core.whole,
    "operator pushes per instance per day before holding for a digest (0: unlimited, count hidden)",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))


def _quiet_hours(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    start, end = map(int, value.split("-"))
    if not (0 <= start < 24 and 0 <= end < 24) or start == end:
        raise ValueError("expected different hours 00-23, e.g. 22-07, or empty")
    return start, end


def _digest_at(value: str) -> int:
    hour, minute = map(int, value.split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("expected HH:MM")
    return hour * 60 + minute


PUSH_HOLD, _ = core.knob(
    "SHAFT_PUSH_HOLD", "1", core.whole, "hold non-urgent notifications for quiet hours and the daily budget (0: off)",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))
MAC_WAIT_H, _ = core.knob(
    "SHAFT_MAC_WAIT_H", "24", core.positive_int, "hours a notification can wait for the operator to use a Mac",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))
PUSH_TOPIC_HOURS, _ = core.knob(
    "SHAFT_PUSH_TOPIC_HOURS", "4", core.whole, "hours to fold repeat topic notifications into the digest (0: off)",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))
QUIET_HOURS, _ = core.knob(
    "SHAFT_QUIET_HOURS", "22-07", _quiet_hours, "local quiet hours for device notifications (empty: none)",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))
DIGEST_AT, _ = core.knob(
    "SHAFT_DIGEST_AT", "07:15", _digest_at, "local digest time, or quiet hours' end if later",
    group="Runs and conversations", services=("runs", "api", "web", "telegram"))


AT_MAC = "at a Mac"
IN_TALK = "in Talk"


def held(row: dict) -> bool:
    return bool(row.get("push_due") or row.get("mac_wait") or row.get("talk_wait"))


def mac_wait(row: dict, now: datetime, state: dict) -> str | None:
    if not row.get("urgent") and state["at_mac"] != "yes":
        return (now + timedelta(hours=MAC_WAIT_H)).isoformat(timespec="seconds")
    return None


def _quiet(now: datetime) -> bool:
    if not QUIET_HOURS:
        return False
    start, end = QUIET_HOURS
    return start <= now.hour < end if start < end else now.hour >= start or now.hour < end


def hold_until(row: dict, sup_dir: Path, now: datetime, sent: int = 0, live: bool = True, *,
               ignore_quiet: bool = False) -> tuple[str, str] | None:
    """(when its device notification is due, why it waits), or None to notify now. Called under the message log's
    write lock: concurrent senders share one budget decision.

    The budget counts the notifications that went out today, not the ones held: a night's held messages go out as one
    digest and leave the day's budget whole. Over the budget only urgent=true or an open conversation (the operator
    is in it) notifies at once; a reply within 2 h of the operator's message waits no quiet hours but keeps to the
    budget (review I14: tundra sent 21 pushes against a budget of 6). `sent`: notifications a trial replay simulated;
    `live=False` (a replay) leaves out today's conversations."""
    if row.get("urgent") or row.get("to") != "operator" or not row.get("alert"):
        return None
    topic = row.get("topic") if PUSH_TOPIC_HOURS else None
    if not topic and not PUSH_HOLD:
        return None
    rows = records(sup_dir) if topic else None
    # As with the daily budget, the log records immediate dispatch decisions, not device receipts.
    previous = max((at for r in rows or () if r.get("topic") == topic
                    and _is_push(r, row["from"]) and not held(r)
                    and 0 <= (now - (at := _time(r["ts"]))).total_seconds() < PUSH_TOPIC_HOURS * 3600), default=None)
    if previous is not None:
        why = f"you notified on topic {topic} at {previous:%H:%M}"
    else:
        if not PUSH_HOLD:
            return None
        from . import runner
        if live and runner.open_conversations(row["from"]):
            return None
        if rows is None:
            rows = records(sup_dir)
        replying = any(r.get("from") == "operator" and r.get("to") == row["from"]
                       and now - timedelta(hours=2) <= _time(r["ts"]) <= now for r in rows)
        quiet = not ignore_quiet and not replying and _quiet(now)
        used = sent + sum(_is_push(r, row["from"]) and not held(r) and _time(r["ts"]).date() == now.date()
                          and _time(r["ts"]) <= now for r in rows)
        over = bool(PUSH_BUDGET) and used >= PUSH_BUDGET
        if not quiet and not over:
            return None
        why = "quiet hours" if quiet else f"over today's budget ({used} of {PUSH_BUDGET} sent)"
    minute = max(DIGEST_AT, QUIET_HOURS[1] * 60 if QUIET_HOURS else 0)
    if QUIET_HOURS and QUIET_HOURS[0] > QUIET_HOURS[1] and minute >= QUIET_HOURS[0] * 60:
        minute = QUIET_HOURS[1] * 60  # a digest configured inside overnight quiet hours waits for their end
    due = now.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    if due <= now:
        due += timedelta(days=1)
    return due.isoformat(timespec="seconds"), why


def _save_claims(path: Path, claimed: set[str]) -> None:
    _save_json(path, sorted(claimed))


def _save_json(path: Path, value) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def digest(send, now: datetime | None = None) -> int:
    """Claim due rows durably before sending one notification. Shared by both periodic forwarders.

    Claims give at-most-once dispatch even after a restart. A crash between the claim and external send
    can lose a notification; external push services do not support transactional exactly-once delivery.
    The original messages always remain in the log and inbox.
    """
    now = now or datetime.now()
    if _quiet(now):
        return 0  # overdue work must not wake the operator in a later quiet window
    sup = core.SUP_DIR
    sup.mkdir(parents=True, exist_ok=True)
    with (sup / "push-digest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = sup / "push-digest.json"
        try:
            sent = set(json.loads(path.read_text()))
        except FileNotFoundError:
            sent = set()
        from . import messages
        try:
            rows = messages.log_rows(sup / "messages.jsonl")
        except FileNotFoundError:
            rows = []
        due = [r for r in rows if r.get("push_due") and not (r.get("mac_wait") or r.get("talk_wait"))
               and not r.get("cancelled")
               and _time(r.get("ts")) and _time(r["push_due"]) <= now and r["file"] not in sent]
        if not due:
            return 0
        claimed = sent | {r["file"] for r in due}
        _save_claims(path, claimed)
        delivered = send({"title": f"SHAFT digest ({len(due)})", "body": _grouped_lines(due),
                          "url": "/overview", "tag": "shaft-digest-" + due[-1]["file"]})
        if not delivered:  # no paired destinations: keep these eligible for the next service/loop
            _save_claims(path, sent)
            return 0
        return 1


def _grouped_lines(rows: list[dict]) -> str:
    from .web_md import first_line
    groups: dict[tuple[str, str, str], list[str]] = {}
    for row in rows:
        name, topic = row["from"], row.get("topic") or ""
        line = first_line(row["text"]) or "(a file)"
        if topic:
            groups.setdefault((name, topic, ""), [f"{name} [{topic}]:"]).append(f"- {line}")
        else:
            groups[(name, "", row["file"])] = [f"{name}: {line}"]
    return "\n".join(line for group in groups.values() for line in group)


class MacAlertRefused(Exception):
    """The channel refused this notification permanently."""


def claimed() -> set[str]:
    """The messages whose waiting notification went out, or is going out now, on any channel."""
    with (core.SUP_DIR / "push-mac.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _all_claims()


def _all_claims() -> set[str]:
    return {file for channel in ("web", "telegram", "desktop")
            for file in _read_claims(core.SUP_DIR / f"push-mac-{channel}.json")}


def _read_claims(path: Path) -> set[str]:
    try:
        return set(json.loads(path.read_text()))
    except FileNotFoundError:
        return set()


# A bot he blocked can be unblocked. Until then nothing else says so: ask Telegram again this often, for this long.
REFUSED_RETRY = timedelta(hours=6)
REFUSED_LIMIT = timedelta(days=7)


def _read_refused(path: Path, now: datetime) -> dict[str, dict]:
    """{file: {"first", "last"}}: when Telegram first and last refused it. 1.23.1 kept a plain list: those are
    asked again at once. It reads this file's keys, so either version can follow the other."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {file: {"first": now.isoformat(timespec="seconds")} for file in data}


def _waiting_channel(row: dict, refused) -> str | None:
    from .channel import can_alert

    own = row["alert"]
    for target in (own, "telegram" if own == "web" else "web"):
        if target == "telegram" and row["file"] in refused:
            continue
        if not can_alert(row["from"], target):
            return target
    return None


def _fitting(channel: str, rows: list[dict], fits) -> list[list[dict]]:
    """The summary's rows in runs that each fit one message, so a send that fails leaves out only its own rows."""
    parts = []
    for row in rows:
        if parts and fits(_waiting_event(channel, [*parts[-1], row])):
            parts[-1].append(row)
        else:
            parts.append([row])
    return parts


def release_at_mac(channel, one, many, now=None, *, eligible=None, fits=None) -> int:
    """Release notifications waiting for a Mac or for Talk to close, with claims shared across channels.
    "desktop" is this Mac's own, for a result not heard in Talk when neither of the others can reach him.

    A callback can raise MacAlertRefused. With `fits(event)`,
    a summary too long for one message goes out as several, each claimed alone; a row alone in its part goes in full."""
    from . import messages, presence, receipts, talk_results

    now = now or datetime.now()
    sup = core.SUP_DIR
    try:
        rows = messages.log_rows(sup / messages.LOG_NAME)
    except FileNotFoundError:
        return 0
    waiting = [(row, _time(row.get("mac_wait"))) for row in rows
               if row.get("alert") in ("web", "telegram") and not row.get("cancelled")
               and not row.get("push_due") and (row.get("mac_wait") or row.get("talk_wait"))]
    if not waiting:
        return 0
    lock_path = sup / "push-mac.lock"
    path = sup / f"push-mac-{channel}.json"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claimed = _all_claims()
    waiting = [(row, limit) for row, limit in waiting if row["file"] not in claimed]
    if not waiting:
        return 0
    active = any(limit is not None for _, limit in waiting) and presence.state(now.timestamp())["at_mac"] == "yes"
    quiet = _quiet(now)
    talks = {(row["from"], row["thread"]) for row, _ in waiting if row.get("talk_wait")}
    open_talks = {key for key in talks if talk_results.is_open(*key)}
    groups = {}
    for row, limit in waiting:
        due = ((row["from"], row["thread"]) not in open_talks if row.get("talk_wait")
               else limit is not None and (active or (not quiet and limit <= now)))
        if due:
            key = ("question", row["file"]) if row.get("kind") == "question" else (
                "summary", row["from"] if channel == "telegram" else "")
            groups.setdefault(key, []).append(row)

    if fits:
        groups = {(*key, i): part for key, group in groups.items()
                  for i, part in enumerate(_fitting(channel, group, fits))}
    refused_path = sup / "push-mac-refused.json"
    archived = sup / "operator-inbox" / "read"
    sent = 0
    for group in groups.values():
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            own = _read_claims(path)
            claimed = _all_claims()
            refusals = _read_refused(refused_path, now)
            refused = {file for file, seen in refusals.items()
                       if (last := _time(seen.get("last"))) and now - last < REFUSED_RETRY}
            closed, unseen = set(), []
            for row in group:
                file = row["file"]
                if file in claimed:
                    continue
                if row.get("talk_wait") and talk_results.is_open(row["from"], row["thread"]):
                    continue
                if (archived / file).exists() or receipts.person_saw(row["from"], file):
                    closed.add(file)
                elif (_waiting_channel(row, refused) or "desktop" if row.get("talk_wait")
                      else _waiting_channel(row, refused)) == channel and (eligible is None or eligible(row)):
                    unseen.append(row)
            files = {row["file"] for row in unseen}
            if closed or files:
                _save_claims(path, own | closed | files)
        if not unseen:
            continue

        error = None
        try:
            delivered = one(unseen[0]) if len(unseen) == 1 else many(_waiting_event(channel, unseen))
            if delivered:
                sent += 1
                continue
        except Exception as exc:
            error = exc
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            given_up = set()
            if isinstance(error, MacAlertRefused):
                refusals, at = _read_refused(refused_path, now), now.isoformat(timespec="seconds")
                for row in unseen:
                    seen = refusals.setdefault(row["file"], {"first": at})
                    seen["last"] = at
                    first = _time(seen["first"])
                    if first and now - first >= REFUSED_LIMIT and _waiting_channel(row, {row["file"]}) is None:
                        given_up.add(row["file"])
            # first: refused and still claimed, nobody would send it
            _save_claims(path, _read_claims(path) - (files - given_up))
            if isinstance(error, MacAlertRefused):
                _save_json(refused_path, refusals)
        reason = "no delivery reported" if error is None else f"{type(error).__name__}: {error}"
        core.log(f"{channel}: waiting notification failed for {', '.join(sorted(files))}: {reason}")
        if given_up:
            core.log(f"{channel}: no longer trying to notify {', '.join(sorted(given_up))}: refused for "
                     f"{REFUSED_LIMIT.days} days; the message is in the chat")
    return sent


def _waiting_event(channel: str, rows: list[dict]) -> dict:
    from .web_alerts import _cid_of_message

    first = rows[0]["from"]
    name, url, cid = "SHAFT", "/overview", ""
    if all(row["from"] == first for row in rows):
        name, url = first, f"/i/{first}/chat"
        threads = {_cid_of_message(row) for row in rows}
        if len(threads) == 1:
            cid = threads.pop()
            if cid != "from":
                url += f"?id={cid}"
        else:
            cid = "from"
    event = {"title": f"{name}: {len(rows)} messages waited for you", "body": _grouped_lines(rows),
             "url": url, "cid": cid, "tag": "shaft-mac-" + rows[-1]["file"]}
    if any(row.get("time_sensitive") for row in rows):
        event["time_sensitive"] = True
    if channel == "telegram":
        event["_sender"] = first
    return event


def _time(text: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(text)
        return at.astimezone().replace(tzinfo=None) if at.tzinfo else at
    except (TypeError, ValueError):
        return None


def records(sup_dir: Path) -> list[dict]:
    """The supervisor's message rows, without history()'s instance-controlled inbox read state."""
    from . import messages
    try:
        rows = messages.logged_rows(sup_dir / "messages.jsonl")
    except FileNotFoundError:
        return []
    return [row for row in rows if not row.get("cancelled") and _time(row.get("ts"))]


def _is_push(row: dict, name: str) -> bool:
    return row.get("from") == name and row.get("to") == "operator" and bool(row.get("alert"))


def usage(name: str, sup_dir: Path, now: datetime | None = None) -> dict | None:
    if not PUSH_BUDGET:
        return None
    now = now or datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"today": sum(_is_push(r, name) and not (r.get("mac_wait") or r.get("talk_wait"))
                         and start <= _time(r["ts"]) <= now
                         for r in records(sup_dir)), "budget": PUSH_BUDGET}


def reactions(name: str, rows: list[dict], sup_dir: Path, now: datetime) -> list[dict]:
    """One outcome per push, using the next operator message or supervisor-logged conversation start.

    No response means none recorded yet as of now, within 24 h. It does not claim causation. Inbox read flags
    and panel dismissals do not establish a response. Timed dismissals are measured separately (#141).
    """
    replies = [_time(r["ts"]) for r in rows if r.get("from") == "operator" and r.get("to") == name]
    try:
        lines = (sup_dir / "supervisor.log").read_text(errors="replace").splitlines()
    except FileNotFoundError:
        lines = []
    pattern = re.compile(r"^\[([^]]+)\] " + re.escape(name) + r": start (?:api|talk)(?: |$)")
    for line in lines:
        if (m := pattern.match(line)) and (at := _time(m[1])):
            replies.append(at)
    replies = sorted(at for at in replies if at and at <= now)
    out = []
    for row in rows:
        if not _is_push(row, name) or (sent := _time(row["ts"])) > now:
            continue
        i = bisect_left(replies, sent)
        delay = replies[i] - sent if i < len(replies) else timedelta.max
        outcome = "within_1h" if delay <= timedelta(hours=1) else (
            "within_24h" if delay <= timedelta(hours=24) else "no_response")
        out.append({"file": row["file"], "ts": row["ts"], "outcome": outcome})
    return out


def recent_judgments(judgments: list[dict], now: datetime) -> list[dict]:
    """The judged cycles of the last 7 days (today and the 6 before), none after `now`."""
    first = (now - timedelta(days=6)).date()
    return [j for j in judgments if (at := _time(j.get("episode_ts"))) and first <= at.date() and at <= now]


def waited_share(recent: list[dict]) -> str:
    """should_have_waited=yes among the judged cycles graded yes or no: "2/5 (40%)", or "not graded"."""
    rated = [j for j in recent if j.get("should_have_waited") in ("yes", "no")]
    yes = sum(j["should_have_waited"] == "yes" for j in rated)
    return f"{yes}/{len(rated)} ({yes / len(rated):.0%})" if rated else "not graded"


def lines(name: str, judgments: list[dict], now: datetime | None = None) -> list[str]:
    now = now or datetime.now()
    days = [(now - timedelta(days=d)).date() for d in range(6, -1, -1)]
    rows = records(core.SUP_DIR)
    daily = {day: 0 for day in days}
    for row in rows:
        if _is_push(row, name) and (at := _time(row["ts"])) <= now and at.date() in daily:
            daily[at.date()] += 1
    budget = f" of budget {PUSH_BUDGET}" if PUSH_BUDGET else ""
    recent = recent_judgments(judgments, now)
    share = waited_share(recent)
    counts = {k: 0 for k in ("within_1h", "within_24h", "no_response")}
    for row in reactions(name, rows, core.SUP_DIR, now):
        if _time(row["ts"]).date() in daily:
            counts[row["outcome"]] += 1
    from . import outcomes
    try:
        outcome_lines = outcomes.lines(name, now)
    except Exception as e:
        outcome_lines = [f"Outcomes could not be read: {type(e).__name__}: {e}"]
    try:
        delivery_lines = outcomes.delivery_lines(name, now)
    except Exception as e:
        delivery_lines = [f"Deliveries could not be read: {type(e).__name__}: {e}"]
    try:
        offer_lines = outcomes.offer_lines(name, now)
    except Exception as e:
        offer_lines = [f"Unprompted offers could not be read: {type(e).__name__}: {e}"]
    return outcome_lines + delivery_lines + offer_lines + [f"pushes to the operator today: {daily[now.date()]}{budget}",
            "pushes per day (last 7 days" + (f", budget {PUSH_BUDGET}/day" if PUSH_BUDGET else "") + "): "
            + ", ".join(f"{day:%m-%d}: {daily[day]}" for day in days),
            f"should_have_waited=yes (last 7 days, judged push cycles): {share}; "
            f"na {sum(j.get('should_have_waited') == 'na' for j in recent)}, "
            f"ungraded {sum(j.get('should_have_waited') not in ('yes', 'no', 'na') for j in recent)}",
            f"operator reactions (last 7 days' pushes, as of now): within 1 h {counts['within_1h']}, "
            f"1–24 h {counts['within_24h']}, no response within 24 h recorded yet {counts['no_response']}"]

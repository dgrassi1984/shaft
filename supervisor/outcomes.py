"""Count deliveries and item-linked operator use for statistics only.

Attachments distinguish documents from messages. The alert records Telegram delivery.
Other messages and documents share the app and web inbox. Mail drafts have no link
to sent mail. `no_link` means there is no item-linked evidence within OUTCOME_WINDOW_H.
Explicit replies use the delivered message's stable `file` identity. An operator quote
can link to a unique delivery. Thumbs and document comments also supply evidence.
Plain chat answers without a link leave use unknown. These statistics never grade,
reward, refuse or impose probation.
"""
from __future__ import annotations

import json
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import unquote

from .core import jsonl_lines
from .docs import LETTERS
from . import core, doc_comments, feedback, metrics, page_message, pushes, reply_links

OUTCOME_WINDOW_H = 48
NAMED = re.compile(rf"(?<![{LETTERS}/])notes/docs/(?:(?!(?<!/)notes/docs/)[{LETTERS} ./,'’()-])+?\.md(?![{LETTERS}./-])")
KINDS = ("followed_up", "edited", "sent", "no_link", "open")


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\[\]\n]+)\](?:\((?:\\\S|[^\s()\\]|\([^\s()]*+\))*+\)|\([^\s)]*\))", r"\1", text)
    text = re.sub(r"[*`]|(?<!\w)_|_(?!\w)", "", text)
    return " ".join(text.split())


def _ratings(name: str, now: datetime) -> tuple[dict, set[str]]:
    # Keep historical plain thumbs as evidence until a delivery rating discards them.
    try:
        lines = jsonl_lines(feedback.FILE.read_text())
    except FileNotFoundError:
        return {}, set()
    ratings, current, files = {}, {}, {}
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not (at := pushes._time(row.get("ts"))) or at > now):
            continue
        fid = row["id"]
        if (row.get("event") == "rated" and row.get("instance") == name and feedback._valid_rating(row)
                and row["target"]["kind"] == "message"):
            file = row["target"]["file"]
            files[fid] = file
            current[file] = row
            if row.get("about") == "delivery":
                ratings.pop(file, None)
            else:
                ratings.setdefault(file, []).append((row["ts"], "followed_up", f"feedback:{fid}", "thumb"))
        elif row.get("event") == "cleared" and fid in files:
            file = files[fid]
            if current.get(file, {}).get("id") == fid:
                del current[file]
    return ratings, {file for file, rating in current.items() if rating.get("about") == "delivery"}


def records(name: str, now: datetime | None = None, since: datetime | None = None) -> list[dict]:
    """Return each delivery with its first link and whether any in-window link is a quote."""
    now = now or datetime.now()
    window = timedelta(hours=OUTCOME_WINDOW_H)
    rows = [r for r in pushes.records(core.SUP_DIR) if isinstance(r.get("file"), str) and r["file"]
            and (at := pushes._time(r.get("ts"))) and (since is None or at >= since) and at <= now]
    times = {r["file"]: pushes._time(r["ts"]) for r in rows}
    delivered = sorted((r for r in rows if r.get("from") == name and r.get("to") == "operator"),
                       key=lambda r: times[r["file"]])
    if not delivered:
        return []
    stamps = [times[r["file"]] for r in delivered]
    bodies = {r["file"]: _plain(r["text"]) if isinstance(r.get("text"), str) else "" for r in delivered}
    by_file = {r["file"]: r for r in delivered}
    replies = {}

    def link_quote(text: object, stamp: str, at: datetime, evidence: str, via: str) -> None:
        if not isinstance(text, str):
            return
        quoted = []
        for block in re.findall(r"(?m)(?:^[^\S\r\n]*>[^\n]*\n?)+", text):
            quote = _plain(re.sub(r"(?m)^[^\S\r\n]*>", "", block))
            quote = quote.removesuffix("…").removesuffix("...").rstrip()
            if len(quote) >= 20:
                quoted.append(quote)
        if not quoted:
            return
        eligible = delivered[bisect_left(stamps, at - window):bisect_right(stamps, at)]
        matched = {item["file"] for item in eligible if any(q in bodies[item["file"]] for q in quoted)}
        if len(matched) == 1:
            target, = matched
            replies.setdefault(target, []).append((stamp, "followed_up", evidence, via))

    for reply in rows:
        if reply.get("from") != "operator" or reply.get("to") != name:
            continue
        at = times[reply["file"]]
        if target := reply.get("in_reply_to"):
            if isinstance(target, str) and target in by_file and at - window <= times[target] <= at:
                replies.setdefault(target, []).append(
                    (reply["ts"], "followed_up", f"message:{reply['file']}", "app or web"))
        else:
            link_quote(reply.get("text"), reply["ts"], at, f"quote:message:{reply['file']}", "inbox quote")
    for turn in metrics._episodes(name, "talk"):
        stamp, talk_id = turn.get("ts"), turn.get("talk_id")
        # The operator's own turns only: a guest's turn carries `speaker` (as commitments._source_rows reads it)
        if (turn.get("role") == "user" and not turn.get("speaker") and isinstance(talk_id, str) and talk_id
                and not str(turn.get("content") or "").startswith(page_message.HEAD)    # a page's words, not his
                and (at := pushes._time(stamp)) and (since is None or since <= at) and at <= now):
            link_quote(turn.get("content"), stamp, at, f"quote:talk:{talk_id}@{stamp}", "conversation")
    for link in reply_links.records():
        target = link["in_reply_to"]
        if link.get("instance") == name and target in by_file:
            key, via = str(link.get("key", "")), link.get("client")
            if via not in ("app", "web", "telegram"):
                prefix, sep, _ = key.partition(":")
                via = {"send": "app or web", "telegram": "telegram"}.get(prefix, "") if sep else ""
            replies.setdefault(target, []).append((link.get("ts"), "followed_up", f"reply:{key}", via))
    ratings, unneeded = _ratings(name, now)
    try:
        comments = doc_comments.threads(name)
    except doc_comments.Refused:
        comments = []
    docs = {}
    for row in delivered:
        attached = row.get("attachments") or []
        paths = {att["path"] for att in attached if isinstance(att, dict) and isinstance(att.get("path"), str)} \
            if isinstance(attached, list) else set()
        text = row.get("text")
        named = set(NAMED.findall(unicodedata.normalize("NFC", unquote(text)))) if isinstance(text, str) else set()
        for path in paths:
            marker = "notes/docs/"
            named.add(unicodedata.normalize("NFC", path[path.index(marker):] if marker in path else path))
        for doc in named:
            docs.setdefault(doc, []).append(row)
    for thread in comments:
        candidates = docs.get("notes/docs/" + thread["doc"], [])
        dates = [times[r["file"]] for r in candidates]
        for post in thread["posts"]:
            at = pushes._time(post.get("ts"))
            if post["by"] != "operator" or at is None or at > now:
                continue
            index = bisect_right(dates, at) - 1
            if index >= 0 and at - dates[index] <= window:
                target = candidates[index]["file"]
                replies.setdefault(target, []).append(
                    (post["ts"], "edited", f"comment:{thread['id']}:{post['pid']}", "doc comment"))
    out = []
    for row in delivered:
        sent = times[row["file"]]
        end = sent + window
        notification_unneeded = row["file"] in unneeded
        links = replies.get(row["file"], []) + ratings.get(row["file"], [])
        links = [(at, kind, evidence, via) for ts, kind, evidence, via in links
                 if (at := pushes._time(ts)) and sent <= at <= end and at <= now]
        if links:
            links.sort(key=lambda link: link[:3])
            at, outcome, evidence, via = links[0]
            if via == "app or web":   # a choice answer also writes an in_reply_to message: name its client if recorded
                via = next((v for *_, v in links if v in ("app", "web", "telegram")), via)
        else:
            outcome, evidence, via = ("no_link" if now >= end else "open"), "", ""
            at = end if now >= end else now
        out.append({"file": row["file"], "ts": row["ts"], "outcome": outcome,
                    "evidence": evidence, "at": at.isoformat(timespec="seconds"), "via": via,
                    "quoted": any(link_evidence.startswith("quote:") for _, _, link_evidence, _ in links),
                    "delivery": "document" if isinstance(row.get("attachments"), list) and row["attachments"] else "message",
                    "channel": "telegram" if row.get("alert") == "telegram" else "app/web",
                    "text": bodies[row["file"]],
                    **({"notification_unneeded": True} if notification_unneeded else {})})
    return out


def draft_records(name: str, now: datetime, since: datetime | None = None) -> list[dict]:
    try:
        drafts = json.loads((core.SUP_DIR / "mail-drafts" / f"{name}.json").read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(drafts, dict):
        return []
    rows = []
    for draft_id, draft in drafts.items():
        if not isinstance(draft, dict) or not (created := pushes._time(draft.get("created"))):
            continue
        if created > now or (since is not None and created < since):
            continue
        subject = draft.get("subject")
        rows.append({"draft_id": draft_id, "ts": created.isoformat(), "delivery": "mail draft", "channel": "mail",
                     "outcome": "open" if now < created + timedelta(hours=OUTCOME_WINDOW_H) else "no_link",
                     "evidence": "", "via": "", "text": " ".join(subject.split()) if isinstance(subject, str) else ""})
    return rows


def _deliveries(name: str, now: datetime) -> list[dict]:
    since = now - timedelta(days=7)
    lookback = since - timedelta(hours=OUTCOME_WINDOW_H)
    rows = [r for r in records(name, now, since=lookback) if pushes._time(r["ts"]) >= since]
    return rows + draft_records(name, now, since=since)


def _delivery_lines(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    groups = {}
    uses = Counter()
    unneeded = Counter()
    for row in rows:
        group = row["delivery"], row["channel"]
        counts = groups.setdefault(group, Counter())
        status = "linked" if row["evidence"] else row["outcome"]
        counts[status] += 1
        if row.get("notification_unneeded"):
            unneeded[group] += 1
        if row["via"]:
            uses[row["via"]] += 1
    lines = [f"deliveries by kind and channel (last 7 days, {OUTCOME_WINDOW_H} h window). "
             "Linked as used is a floor. Plain chat answers and mail drafts have no use link."]
    for (delivery, channel), counts in sorted(groups.items()):
        total = sum(counts.values())
        line = (f"{delivery} · {channel}: delivered {total} — linked as used {counts['linked']}, "
                f"no link {counts['no_link']}, open {counts['open']}")
        if delivery == "mail draft":
            line += " (cannot be linked)"
        elif total < 10:
            line += " (too few to read a rate)"
        else:
            line += f"; used ≥ {100 * counts['linked'] // total}% of {total} (a floor)"
        if count := unneeded[delivery, channel]:
            line += f" · notification not needed {count}"
        lines.append(line)
    use_order = ("app", "web", "app or web", "telegram", "conversation", "inbox quote", "thumb", "doc comment")
    labels = {"app or web": "app or web (before per-client recording)"}
    linked = [f"{labels.get(via, via)} {uses[via]}" for via in use_order if uses[via]]
    lines.append("linked uses by where he answered: " + (", ".join(linked) or "none"))
    return lines


def delivery_lines(name: str, now: datetime | None = None) -> list[str]:
    return _delivery_lines(_deliveries(name, now or datetime.now()))


def record_text(name: str, limit: int = 20, as_of: datetime | None = None) -> str:
    rows = _deliveries(name, as_of or datetime.now())
    if not rows:
        return "No deliveries in the last 7 days."
    lines = _delivery_lines(rows)
    newest = sorted(rows, key=lambda row: pushes._time(row["ts"]))[-limit:] if limit > 0 else []
    for row in newest:
        at = pushes._time(row["ts"])
        via = f" via {row['via']}" if row["via"] else ""
        unneeded = " · Notification not needed" if row.get("notification_unneeded") else ""
        lines.append(f"{at:%Y-%m-%d %H:%M} · {row['delivery']} · {row['channel']} · "
                     f"{row['outcome']}{via}{unneeded} · {row['text'][:80]}")
    return "\n".join(lines)


def lines(name: str, now: datetime | None = None) -> list[str]:
    now = now or datetime.now()
    since = now - timedelta(days=7, hours=OUTCOME_WINDOW_H)
    rows = [r for r in records(name, now, since=since) if now - timedelta(days=7) <= pushes._time(r["ts"]) <= now]
    if not rows:
        return []
    return [f"operator outcomes (last 7 days' messages, {OUTCOME_WINDOW_H} h window; a floor, "
            "includes conversation quotes, plain chat without a link remains unknown): "
            + ", ".join(f"{k} {sum(r['outcome'] == k for r in rows)}" for k in KINDS if k != "sent")
            + "; sent: missing draft-to-sent record"]


def offer_lines(name: str, now: datetime | None = None, weeks: int = 3) -> list[str]:
    """Weekly reply counts for judged self-origin offers, counting any in-window quote."""
    now = now or datetime.now()
    self_judged = {j["episode_ts"] for j in metrics.judgments(name, core.SUP_DIR) if j.get("origin") == "self"}
    if not self_judged:
        return []
    cycles = []
    for episode in metrics.checked_live_episodes(name):
        stamp = episode.get("ts")
        start = pushes._time(episode.get("run_started"))
        end = pushes._time(stamp)
        if start and end and start <= end <= now and stamp in self_judged:
            cycles.append((start, end))
    if not cycles:
        return []

    week = timedelta(days=7)
    offers = []
    for row in records(name, now, since=now - weeks * week):
        sent = pushes._time(row["ts"])
        if any(start <= sent <= end for start, end in cycles):
            kind = ("quote" if row["quoted"] else "otherwise") if row["evidence"] else row["outcome"]
            offers.append((sent, kind))
    lines = []
    for i in range(weeks):
        end = now - i * week
        counts = dict.fromkeys(("quote", "otherwise", "no_link", "open"), 0)
        for sent, kind in offers:
            if end - week < sent <= end:
                counts[kind] += 1
        lines.append(f"unprompted offers, week to {end:%m-%d} (self-origin cycles): {sum(counts.values())} — "
                     f"replied by quote {counts['quote']}, other link (reply, thumb or comment) {counts['otherwise']}, "
                     f"no reply {counts['no_link']}, open {counts['open']}")
    return lines

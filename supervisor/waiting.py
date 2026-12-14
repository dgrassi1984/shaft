"""Items waiting for the operator for the app sidebar."""
from __future__ import annotations

import re
import sys
from datetime import datetime
from urllib.parse import quote

from . import core, messages, web_chat
from .app_api import stamp


def _item(kind, ident, instance, title, *, detail=None, at=None, until=None, cid=None, key=None):
    # one plain line: the list shows it as text, so Markdown emphasis and code marks would show as symbols
    title = re.sub(r"(\*\*|__|`)", "", " ".join(title.splitlines())).strip()
    if len(title) > 120:
        title = title[:120] + "…"
    return {"kind": kind, "id": ident, "instance": instance, "title": title, "detail": detail,
            "at": at, "until": until, "cid": cid, "key": key}


def _approvals(names):
    from . import calendar_proposals

    for row in calendar_proposals.pending_rows():
        if row["instance"] in names:
            proposal = calendar_proposals.view(row)
            yield _item("approval", row["id"], row["instance"], f'{proposal["headline"]}: {proposal["title"]}',
                        detail=proposal["when"] or None, at=row["created_at"], until=row["expires_at"])


def _open_chat(name, cid):
    if not cid:
        return None
    chat = web_chat.from_chat(name) if cid == web_chat.FROM else web_chat.load(cid)
    if chat and chat.get("instance") == name and chat.get("state") != "ended":
        return chat
    return None


def _question_chat(name, row):
    if "talk" not in row and not row.get("thread"):
        # A legacy row (no `talk` key): web_chat.sent_during shows it, by time span, in every open thread made before
        # it, and From never does. The newest of those threads holds it; Main when none does.
        spans = [c for c in web_chat.chats(name) if c.get("state") != "ended" and not web_chat.is_from(c)
                 and c.get("created", "") <= row["ts"]]
        return max(spans, key=lambda c: c.get("created", ""))["id"] if spans else web_chat.FROM
    chat = _open_chat(name, row.get("thread"))
    if chat and not web_chat.is_from(chat):
        return chat["id"]
    if not row.get("re") and row.get("via") != messages.BACKGROUND:
        chat = _open_chat(name, web_chat.thread_of_talk(name, row.get("talk")))
        if chat and not web_chat.is_from(chat):
            return chat["id"]
    return web_chat.FROM


def _questions(names, history):
    from . import questions

    answers = questions.answers()
    for row in messages.history() if history is None else history:
        name = row["from"]
        if (name in names and row["to"] == "operator" and row.get("kind") == "question"
                and not row.get("read") and answers.get(row["file"], {}).get("answer") is None):
            key = "s" + quote(row["file"], safe="")
            title = next((line.strip() for line in row["text"].splitlines() if line.strip()), "")
            yield _item("question", key, name, title, at=row["ts"], cid=_question_chat(name, row), key=key)


def _reminders(names):
    from . import reminders

    for row in reminders.listing(limit=sys.maxsize):
        if row["due"] and (row["instance"] is None or row["instance"] in names):
            detail = next(iter((row["body"] or "").splitlines()), "").strip() or None
            yield _item("reminder", row["id"], row["instance"], row["title"], detail=detail, at=row["fire_at"])


def _contacts(names):
    from . import contacts, contacts_messages

    summaries = contacts_messages.summaries()
    if not summaries:
        return
    for contact in contacts._listing_data()["contacts"].values():
        ident, name = contact["id"], contact["instance"]
        summary = summaries.get(ident, {})
        waiting = summary.get("waiting", 0)
        if name in names and waiting > 0 and not contact.get("removing"):
            detail = "1 message waiting" if waiting == 1 else f"{waiting} messages waiting"
            yield _item("contact", ident, name, contact["name"], detail=detail, at=summary.get("last_at"))


def _started(item):
    at = item["at"]
    try:
        return at if isinstance(at, (int, float)) else datetime.fromisoformat(at).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return float("inf")


def items(names: list[str], *, history: list[dict] | None = None) -> list[dict]:
    """List each kind in sidebar order. The instances route can reuse its message history."""
    included = set(names)
    out = []
    for kind, source in (
        ("approval", _approvals(included)),
        ("question", _questions(included, history)),
        ("reminder", _reminders(included)),
        ("contact", _contacts(included)),
    ):
        group = []
        try:
            group.extend(source)
        except Exception as exc:
            core.log(f"waiting: {kind}: {type(exc).__name__}: {exc}")
        group.sort(key=_started)
        for item in group:
            item["at"], item["until"] = stamp(item["at"]), stamp(item["until"])
        out.extend(group)
    return out


def count_items(rows: list[dict]) -> dict:
    by_instance = {}
    for row in rows:
        if (name := row["instance"]) is not None:
            by_instance[name] = by_instance.get(name, 0) + 1
    return {"count": len(rows), "by_instance": by_instance}


def counts(names: list[str]) -> dict:
    return count_items(items(names))

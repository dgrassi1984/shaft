"""Items that need the operator's attention and counts for the Work badge."""
from __future__ import annotations

import re
import sys
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote

from . import core, messages, web_chat
from .app_api import stamp


# No instance waits on these items, and their sidebar rows have badges of their own.
_NON_BLOCKING_KINDS = frozenset({"reminder", "meeting"})


def _item(kind, ident, instance, title, *, detail=None, at=None, until=None, cid=None, key=None,
          file=None, choices=None, text=None, rev=None, voices=None):
    # one plain line: the list shows it as text, so Markdown emphasis and code marks would show as symbols
    title = " ".join(title.splitlines()).strip()
    if kind != "meeting":
        title = re.sub(r"(\*\*|__|`)", "", title).strip()
    if len(title) > 120:
        title = title[:120] + "…"
    return {"kind": kind, "id": ident, "instance": instance, "title": title, "detail": detail,
            "at": at, "until": until, "cid": cid, "key": key, "file": file, "choices": choices, "text": text,
            "rev": rev, "work": None, "voices": voices}


def _approvals(names):
    from . import calendar_proposals

    for row in calendar_proposals.pending_rows():
        if row["instance"] in names:
            proposal = calendar_proposals.view(row)
            yield _item("approval", row["id"], row["instance"], f'{proposal["headline"]}: {proposal["title"]}',
                        detail=proposal["when"] or None, at=row["created_at"], until=row["expires_at"])


def _owned_chat(name, cid):
    if not cid:
        return None
    chat = web_chat.from_chat(name) if cid == web_chat.FROM else web_chat.load(cid)
    if chat and chat.get("instance") == name:
        return chat
    return None


def _question_chat(name, row):
    if "talk" not in row and not row.get("thread"):
        # A legacy row (no `talk` key): web_chat.sent_during shows it, by time span, in every thread that was open when
        # it came, and From never does. The newest open one of those holds it, else the newest ended; Main when none does.
        def holds(c):
            end = c.get("first_ended") or (c.get("ended") if c.get("state") == "ended" else None) or "9999"
            return not web_chat.is_from(c) and c.get("created", "") <= row["ts"] <= end
        spans = [c for c in web_chat.chats(name) if holds(c)]
        return max(spans, key=lambda c: (c.get("state") != "ended", c.get("created", "")))["id"] if spans else web_chat.FROM
    if row.get("thread"):
        chat = _owned_chat(name, row["thread"])
    elif not row.get("re") and row.get("via") != messages.BACKGROUND:
        chat = _owned_chat(name, web_chat.thread_of_talk(name, row.get("talk")))
    else:
        chat = None
    if chat and not web_chat.is_from(chat):
        return chat["id"]
    return web_chat.FROM


def _now() -> datetime:
    return datetime.now()


def _parse_ts(ts: object) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _older_than(ts: object, days: int, now: datetime) -> bool:
    at = _parse_ts(ts)
    return at is not None and now - at > timedelta(days=days)


def _superseded(name: str, cid: str, question_at: datetime | None,
                latest_user: dict[tuple[str, str], datetime | None]) -> bool:
    if question_at is None:
        return False
    slot = (name, cid)
    if slot not in latest_user:
        chat = web_chat.from_chat(name) if cid == web_chat.FROM else web_chat.load(cid)
        latest = None
        if chat and chat.get("instance") == name:
            for turn in chat.get("turns") or []:
                if turn.get("role") == "user" and not turn.get("hidden") and not turn.get("page"):
                    ts = _parse_ts(turn.get("ts"))
                    if ts is not None and (latest is None or ts > latest):
                        latest = ts
        latest_user[slot] = latest
    latest = latest_user[slot]
    return latest is not None and latest > question_at


def _open_questions(names, history=None):
    from . import questions

    answers = questions.answers()
    for row in messages.shared() if history is None else history:
        if (row["from"] in names and row["to"] == "operator" and row.get("kind") == "question"
                and not row.get("read") and answers.get(row["file"], {}).get("answer") is None):
            yield row


def _questions(names, history):
    from . import docs_card, file_card, outbox
    now = _now().astimezone()
    latest_user: dict[tuple[str, str], datetime | None] = {}
    for row in _open_questions(names, history):
        sent_at = _parse_ts(row.get("ts"))
        if sent_at is not None and now - sent_at > timedelta(days=core.WAITING_QUESTION_DAYS):
            continue
        name = row["from"]
        cid = _question_chat(name, row)
        if _superseded(name, cid, sent_at, latest_user):
            continue
        key = "s" + quote(row["file"], safe="")
        title = next((line.strip() for line in row["text"].splitlines() if line.strip()), "")
        text = row["text"].strip()
        if len(text) > 2000:
            text = text[:2000] + "…"
        # The list can cut proposals and tickets. Open their full card to approve.
        choices = row.get("choices")
        request = file_card.of_message(name, row) if choices else None
        if request and request["want"]["kind"] == "photo":
            title = request["want"]["purpose"]
        if choices and (request or docs_card.of_message(name, row) or outbox.ticket_of(name, row)):
            choices = None
        yield _item("question", key, name, title, at=row["ts"], cid=cid, key=key,
                    file=row["file"], choices=deepcopy(choices), text=text)


def _asks(name, data, history, question_files):
    now = _now().astimezone()
    latest_user = {}
    asked = {r["ask"]["file"]: r["ask"]["quote"] for r in data["records"].values() if r["ask"]}
    for row in history:
        file = row.get("file")
        if (row.get("from") != name or row.get("to") != "operator" or file not in asked
                or file in question_files or row.get("kind") == "question" or "ask:" + file in data["dismissed"]
                or row.get("cancelled")):
            continue
        at = _parse_ts(row.get("ts"))
        if at is None or now - at > timedelta(days=core.WAITING_QUESTION_DAYS):
            continue
        cid = _question_chat(name, row)
        if not _superseded(name, cid, at, latest_user):
            yield _item("ask", file, name, asked[file], at=row["ts"], cid=cid,
                        key="s" + quote(file, safe=""), file=file, text=asked[file])


def _work_items(names, history, question_files, stores, lookups):
    from . import work

    for name in sorted(names):
        data = stores[name]
        yield from _asks(name, data, history, question_files)
        for row in work.draft_items(name, data):
            draft = _item("draft", row["draft_id"], name, row["text"], at=row["ts"], cid=row.get("cid"))
            question = question_files.get(row.get("card"))
            if question is not None and question["instance"] == name:
                question["work"] = work.linked_item_work(lookups[name], draft)
            else:
                yield draft


def ignore_items(names, ids):
    from . import meetings, work

    rows = {f'{r["kind"]}:{r["id"]}': r for r in items(names)
            if r["kind"] in ("ask", "draft") or (r["kind"] == "meeting" and r["voices"])}
    ignored, skipped = 0, []
    for ident in ids:
        row = rows.pop(ident, None)
        if row is None:
            skipped.append(ident)
            continue
        if row["kind"] == "meeting":
            try:
                meetings.update(row["id"], {"leave_unnamed": True})
            except (meetings.Missing, meetings.Conflict):
                skipped.append(ident)
                continue
        else:
            work.dismiss(row["instance"], [ident])
        ignored += 1
    return ignored, skipped


def _is_plain_name(name: str) -> bool:
    return (bool(name) and "/" not in name and "\\" not in name and "\0" not in name
            and ".." not in name and Path(name).name == name)


def _key_file(key: str) -> str | None:
    if not isinstance(key, str) or not key.startswith("s"):
        return None
    name = unquote(key[1:])
    return name if _is_plain_name(name) else None


def ignore(names: list[str], keys: list[str] | None = None,
           older_than_days: int | None = None) -> tuple[int, list[str]]:
    """Archive open operator-inbox questions by feed key or age (days; 0 archives all open questions)."""
    if (keys is None) == (older_than_days is None):
        raise ValueError("pass either keys or older_than_days")
    if older_than_days is not None and (type(older_than_days) is not int or older_than_days < 0):
        raise ValueError("older_than_days must be a non-negative integer")
    included = set(names)
    open_rows = list(_open_questions(included))
    ignored = 0
    skipped: list[str] = []
    if keys is not None:
        open_files = {row["file"] for row in open_rows}
        for key in keys:
            file = _key_file(key)
            if file is None or file not in open_files:
                skipped.append(key)
                continue
            path = messages.OPERATOR_INBOX / file
            if not path.is_file() or path.is_symlink():
                skipped.append(key)
                continue
            try:
                messages._archive(path)
            except FileNotFoundError:
                skipped.append(key)
                continue
            open_files.discard(file)
            ignored += 1
        return ignored, skipped
    now = _now().astimezone()
    seen: set[str] = set()
    for row in open_rows:
        file = row["file"]
        if file in seen or not _is_plain_name(file):
            continue
        if older_than_days > 0 and not _older_than(row.get("ts"), older_than_days, now):
            continue
        path = messages.OPERATOR_INBOX / file
        if not path.is_file() or path.is_symlink():
            continue
        seen.add(file)
        try:
            messages._archive(path)
        except FileNotFoundError:
            continue
        ignored += 1
    return ignored, skipped


def _reminders(names):
    from . import reminders

    for row in reminders.listing(limit=sys.maxsize):
        if row["due"] and (row["instance"] is None or row["instance"] in names):
            detail = next(iter((row["body"] or "").splitlines()), "").strip() or None
            yield _item("reminder", row["id"], row["instance"], row["title"], detail=detail, at=row["fire_at"],
                        rev=row["rev"])


def _contacts(names):
    from . import contacts, contacts_messages

    approvals = contacts_messages.waiting_approvals()
    if not approvals:
        return
    for contact in contacts._listing_data()["contacts"].values():
        ident, name = contact["id"], contact["instance"]
        if name in names and ident in approvals and not contact.get("removing"):
            count, at = approvals[ident]
            detail = "1 message to approve" if count == 1 else f"{count} messages to approve"
            yield _item("contact", ident, name, contact["name"], detail=detail, at=at)


def _logins(names):
    from . import logins

    for name in sorted(names):
        for key, entry in core.read_secrets(core.INSTANCES / name).items():
            if not logins.is_login(entry) or not logins.sound(entry):
                continue
            state = logins.state(entry)
            if state not in {"waiting", "changed", "code"}:
                continue
            hosts = entry["recipe" if state == "code" else "proposed"]["hosts"]
            try:
                if not hosts or any(host != core._key_host(host) for host in hosts):
                    continue
            except ValueError:
                continue
            action = {"waiting": "Fill in the login", "changed": "Approve the changed login",
                      "code": "Enter the sign-in code"}[state]
            yield _item("login", f"{name}:{key}", name, key, detail=f"{action} for {', '.join(hosts)}",
                        at=entry.get("created") if state == "waiting" else None)


def _ssh_hosts(names, tool_settings):
    from . import ssh

    for name in sorted(names):
        rows = ssh.hosts(name) if tool_settings is None else ssh._rows(tool_settings[name].get("ssh"))
        for row in rows:
            if row["changed"]:
                yield _item("ssh", f"{name}:{row['id']}", name, row["label"],
                            detail="Its host key changed. Nothing connects until you review it")


def _meetings():
    from . import meetings

    for row in meetings.waiting_meetings():
        voices = row["voices"]
        parts = ["Needs an account"] if row["unfiled"] else []
        if voices:
            parts.append(f"{voices} voice{'s' if voices != 1 else ''} to name")
        yield _item("meeting", row["id"], None, row["title"], detail=" · ".join(parts), at=row["at"], voices=voices)


def _started(item):
    at = item["at"]
    try:
        return at if isinstance(at, (int, float)) else datetime.fromisoformat(at).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return float("inf")


def items(names: list[str], *, history: list[dict] | None = None) -> list[dict]:
    """List each kind in sidebar order. The instances route can reuse its message history."""
    return _items(names, history=history)


def _items(names, *, history=None, stores=None, tool_settings=None):
    from . import work

    included = set(names)
    history = messages.shared() if history is None else history
    if stores is None:
        stores = {name: work.load(name) for name in included}
    lookups = {name: work.item_work_lookup(data) for name, data in stores.items()}
    out = []
    for kind, source in (
        ("approval", _approvals(included)),
        ("question", _questions(included, history)),
        ("reminder", _reminders(included)),
        ("contact", _contacts(included)),
        ("login", _logins(included)),
        ("ssh", _ssh_hosts(included, tool_settings)),
        ("meeting", _meetings()),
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
    question_files = {r["file"]: r for r in out if r["kind"] == "question"}
    try:
        extra = list(_work_items(included, history, question_files, stores, lookups))
        extra.sort(key=lambda r: (r["kind"], _started(r)))
        for item in extra:
            item["at"] = stamp(item["at"])
        out.extend(extra)
    except Exception as exc:
        core.log(f"waiting: work: {type(exc).__name__}: {exc}")
    for item in out:
        if item["instance"] in stores:
            item["work"] = work.linked_item_work(lookups[item["instance"]], item) or item["work"]
    return out


def count_items(rows: list[dict]) -> dict:
    count = 0
    by_instance = {}
    for row in rows:
        if row["kind"] in _NON_BLOCKING_KINDS:
            continue
        count += 1
        if (name := row["instance"]) is not None:
            by_instance[name] = by_instance.get(name, 0) + 1
    return {"count": count, "by_instance": by_instance}


def counts(names: list[str]) -> dict:
    return count_items(items(names))

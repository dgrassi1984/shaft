"""What the operator let an instance repeat without a card, for a while. Stdlib only.

Made only by the operator's press on a card (action_ticket.allow): it covers exactly the request that card showed (the
same shortcut and input, or the same SSH command or copy on the same host with the same key), for DAYS and USES. It adds
no access: the grant, the host key and the class entitlement are checked at every run as for an approved card, and an
over-reach ends every allowance. A use is taken under the lock before anything runs, so two runs at once never share the
last one, and a stop holds from the next take on.

  terms()                      what a card offers
  create(name, draft, at)      from the approved card
  take(name, app, where, job)  one use of the allowance that covers this request, or None
  stop(name, id) / end(...)    the operator stops one; a grant taken back or an over-reach ends its own
  shown(name)                  the ones in force and the last attempts, for the apps
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import time
from datetime import datetime
from pathlib import Path

from . import core, jsonl

DAYS, USES = 7, 20
KEEP_S = 30 * 86400         # an ended one is kept this long, so an attempt it no longer covers is logged with the reason
LOG_SHOWN = 50
WHY = {"stopped": "you stopped it", "expired": "its time was over", "used up": "every run it allowed was used",
       "access": "the access it needs was taken back", "over-reach": "you marked an action as going too far"}


def terms() -> dict:
    return {"days": DAYS, "uses": USES}


def store() -> Path:
    return core.SUP_DIR / "allowances"


def files(name: str) -> list[Path]:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("bad instance name")
    return [store() / f"{name}{suffix}" for suffix in (".json", ".lock", ".jsonl")]


@contextlib.contextmanager
def _rows(name: str):
    """The rows under the lock, saved when the body changed them."""
    path, lock, _ = files(name)
    store().mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        try:
            text = path.read_text()
        except FileNotFoundError:
            text = "[]"
        rows = json.loads(text)
        yield rows
        now = time.time()
        for r in rows:          # what is over stays over, whatever the clock says later
            if not r.get("ended") and (why := _ended(r, now)):
                r.update(ended=why, ended_at=now)
        kept = json.dumps([r for r in rows if not r.get("ended") or now - r["ended_at"] < KEEP_S], ensure_ascii=False,
                          indent=1)
        if kept != text:
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as out:
                out.write(kept)
                out.flush()
                os.fsync(out.fileno())   # a use is counted before its action runs, also across a power cut
            os.replace(tmp, path)


def _ended(row: dict, now: float) -> str:
    """Why it covers nothing any more, or ""."""
    return row.get("ended") or ("expired" if now >= row["expires"] else "used up" if row["used"] >= row["uses"] else "")


def _same(job: dict) -> dict:
    """What must be equal. How long a command may take (at most ssh.RUN_TIMEOUT_S) is not on its card and may differ."""
    return {k: v for k, v in job.items() if k != "timeout"}


def _log(name: str, row: dict, allowed: bool, why: str = "") -> None:
    """Every attempt, by the allowance's id: the request itself stays in the allowance, as it may hold private text."""
    with files(name)[2].open("a") as out:
        out.write(json.dumps({"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "id": row["id"],
                              "app": row["app"], "label": row["label"], "allowed": allowed,
                              **({"why": why} if why else {})}, ensure_ascii=False) + "\n")


def create(name: str, draft: dict) -> dict:
    """The allowance the operator chose on this draft's card. Asked twice for one card, it is still one."""
    with _rows(name) as rows:
        now = time.time()
        if row := next((r for r in rows if r["draft"] == draft["id"] and not _ended(r, now)), None):
            return dict(row)
        given = draft["allow"]
        row = {"id": f"a-{secrets.token_hex(6)}", "draft": draft["id"], "app": draft["app"],
               "where": draft["conversation"], "label": draft["label"], "job": draft["job"], "created": now,
               "expires": now + given["days"] * 86400, "uses": given["uses"],
               # an answer taken back and given again goes on from the runs already made
               "used": sum(r["used"] for r in rows if r["draft"] == draft["id"])}
        rows.append(row)
        return dict(row)


def take(name: str, app: str, where: str, job: dict) -> dict | None:
    """One use, counted before the action runs: one that then fails is used too."""
    if not files(name)[0].exists():
        return None
    with _rows(name) as rows:
        now = time.time()
        same = [r for r in rows if (r["app"], r["where"]) == (app, where) and _same(r["job"]) == _same(job)]
        if row := next((r for r in same if not _ended(r, now)), None):
            row["used"] += 1
            _log(name, row, True)
            return dict(row)
        if same:
            _log(name, same[-1], False, _ended(same[-1], now))
        return None


def _end(name: str, which, why: str) -> list[dict]:
    if not files(name)[0].exists():
        return []
    with _rows(name) as rows:
        now = time.time()
        hit = [r for r in rows if not _ended(r, now) and which(r)]    # one already over is marked so by _rows
        for r in hit:
            r.update(ended=why, ended_at=now)
        return [dict(r) for r in hit]


def stop(name: str, ident: str) -> dict | None:
    """The operator stops one: None when it was over already."""
    return next(iter(_end(name, lambda r: r["id"] == ident, "stopped")), None)


def end_all(name: str, why: str) -> None:
    _end(name, lambda r: True, why)


def end_draft(name: str, draft_id: str) -> None:
    _end(name, lambda r: r["draft"] == draft_id, "stopped")


def keep_access(name: str, app: str, places) -> None:
    """End those of `app` whose shortcut or host is no longer granted: a new grant starts with none."""
    _end(name, lambda r: r["app"] == app and r["where"] not in places, "access")


def _detail(job: dict) -> str:
    if job.get("kind") == "run":
        return job["command"] + (f"\n\nInput:\n{job['input']}" if job["input"] else "")
    if job.get("kind") == "put":
        return f"Copy {job['local']} to {job['remote']}"
    if job.get("kind") == "get":
        return f"Copy {job['remote']} into its folder"
    return (f"Input file: {job['input_file']}" if job.get("input_file") else
            f"Input:\n{job['input']}" if job.get("input") else "No input")


def shown(name: str) -> dict:
    """{active: [...], log: [...]}, newest first."""
    stamp = lambda t: datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")   # noqa: E731
    path, _, log = files(name)
    try:
        rows = json.loads(path.read_text())
    except FileNotFoundError:
        return {"active": [], "log": []}
    now = time.time()
    return {"active": [{"id": r["id"], "app": "ssh" if r["app"] == "ssh" else "shortcut", "label": r["label"],
                        "detail": _detail(r["job"]), "created": stamp(r["created"]), "expires": stamp(r["expires"]),
                        "uses": r["uses"], "used": r["used"]} for r in reversed(rows) if not _ended(r, now)],
            "log": [{"ts": r["ts"], "id": r["id"], "label": r["label"], "allowed": r["allowed"],
                     "why": WHY.get(r.get("why"), "")} for r in list(jsonl.rows(log))[:-LOG_SHOWN - 1:-1]]}

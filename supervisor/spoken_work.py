"""A spoken reply that queues work asks the scheduler to start a cycle for it."""
from __future__ import annotations

import contextlib
import os
import re
from datetime import datetime
from pathlib import Path

from . import core

WHY = "spoken work "
STAMP = "%Y%m%d-%H%M%S-%f"
QUEUED = re.compile(r"([0-9]{8}-[0-9]{6}-[0-9]{6})-[0-9a-f]{8}-from-self\.md")


def files(root: Path, talk_id: str, since: datetime) -> list[str]:
    """Names queued for this conversation since the turn began. A moved file or link counts for nothing."""
    found = []
    for name in core.list_beneath(root, "inbox"):
        match = QUEUED.fullmatch(name)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match[1], STAMP)
        except ValueError:   # a name can look like a stamp without being a date
            continue
        if stamp < since:
            continue
        text = core.safe_read(root, f"inbox/{name}", default="", errors="replace")
        kind = conversation = ""
        for line in text.splitlines():
            if not line.strip():
                break   # words in the message body are not headers
            if line.startswith("Kind: "):
                kind = line.removeprefix("Kind: ")
            if line.startswith("Conversation: "):
                conversation = line.removeprefix("Conversation: ").partition(" — ")[0]
        if kind == "queued from conversation" and conversation == talk_id:
            found.append(name)
    return found


def asked(name: str, talk_id: str, since: datetime) -> None:
    """Like an event wake, this requires a positive interval and an unpaused instance. The work is already queued."""
    try:
        from . import autonomy, jobs
        if core.paused(name) or autonomy.wake_interval(name) is None:
            return
        for file in files(core.instance_root(name), talk_id, since):
            why = WHY + file
            jobs.request_wake(name, why, now=True)
            core.log(f"{name}: wake asked — {why}")
    except (Exception, SystemExit) as e:
        with contextlib.suppress(Exception):
            core.log(f"{name}: could not ask a wake for spoken work: {type(e).__name__}: {e}")


def again(name: str) -> None:
    """A wake that found the instance busy did nothing: work asked for aloud and still waiting asks for another. At the
    scheduler's own pace (not `now`), which starts it only once the instance is idle."""
    try:
        from . import autonomy, jobs
        if core.paused(name) or autonomy.wake_interval(name) is None:
            return
        root = core.instance_root(name)
        for file in core.list_beneath(root, "inbox"):
            if QUEUED.fullmatch(file):
                head = core.safe_read(root, f"inbox/{file}", default="", errors="replace").partition("\n\n")[0]
                if "Asked: aloud" in head.splitlines():
                    jobs.request_wake(name, WHY + file)
    except (Exception, SystemExit) as e:
        with contextlib.suppress(Exception):
            core.log(f"{name}: could not ask a wake again for spoken work: {type(e).__name__}: {e}")


def done(name: str, by: list[str]) -> bool:
    """A wake solely for spoken work is redundant once its files leave the inbox. An unreadable inbox proves nothing."""
    if not by or not all(reason.startswith(WHY) for reason in by):
        return False
    try:
        fd = core.dir_beneath(core.instance_root(name), ("inbox",))
        try:
            inbox = set(os.listdir(fd))
        finally:
            os.close(fd)
    except FileNotFoundError:
        return True
    except (OSError, core.UnsafePath, SystemExit):
        return False
    return all(reason.removeprefix(WHY) not in inbox for reason in by)

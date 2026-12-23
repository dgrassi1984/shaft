"""SHAFT's on-disk state: self-model, goals, journal, episodes.

Everything is plain text. The journal is append-only; the self-model is
replaced only through an explicit, validated edit (see selfedit.py).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import re
import os
import tempfile
from datetime import datetime
from pathlib import Path

from . import clock

ENTRY_SEPARATOR = "\n---\n"


DATED_HEADING = re.compile(r"\A#{1,6}[ \t]*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}[^\n]*\n+")


class State:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.self_md = self.root / "self" / "self.md"
        self.goals_md = self.root / "self" / "goals.md"
        self.journal = self.root / "memory" / "journal.md"
        self.episodes_dir = self.root / "memory" / "episodes"

    # -- reading --------------------------------------------------------------
    def read(self, path: Path) -> str:
        return path.read_text() if path.exists() else ""

    def journal_entries(self) -> list[str]:
        """Entries are the `---`-separated blocks that start with a `## ` heading."""
        text = self.read(self.journal)
        return [block.strip() for block in text.split(ENTRY_SEPARATOR)
                if block.strip().startswith("## ")]

    def recent_journal(self, max_chars: int) -> tuple[str, int, int]:
        """Newest entries that fit in max_chars, oldest first.

        Returns (text, entries_included, entries_total). The newest entry is
        always included — cut from the front with a marker if it alone is too big.
        """
        entries = self.journal_entries()
        picked: list[str] = []
        used = 0
        for entry in reversed(entries):
            if picked and used + len(entry) > max_chars:
                break
            if not picked and len(entry) > max_chars:
                entry = "[...start of entry cut for length...]\n" + (entry[-max_chars:] if max_chars > 0 else "")
                # (entry[-0:] is the whole entry: a budget of 0 kept everything)
            picked.append(entry)
            used += len(entry)
        picked.reverse()
        return ENTRY_SEPARATOR.join(picked), len(picked), len(entries)

    def last_episode(self) -> dict | None:
        files = sorted(self.episodes_dir.glob("*.jsonl"))
        for path in reversed(files):
            lines = [l for l in path.read_text().splitlines() if l.strip()]
            if lines:
                return json.loads(lines[-1])
        return None

    # -- writing --------------------------------------------------------------
    def append_journal(self, title: str, body: str, when: datetime | None = None) -> None:
        when = when or clock.now()
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        # A model sometimes opens its text with a dated heading of its own ("## 2026-10-13 10:09 — ..."):
        # the journal already writes one, so drop the copy (section headings like "## What happened" stay).
        body = DATED_HEADING.sub("", body.strip())
        entry = f"{ENTRY_SEPARATOR}## {when:%Y-%m-%d %H:%M} — {title}\n\n{body.strip()}\n"
        with mind_lock(self.root), self.journal.open("a") as f:
            f.write(entry)

    def append_episode(self, record: dict) -> None:
        when = clock.now()
        record = {"ts": when.isoformat(timespec="seconds"), **record}
        self.episodes_dir.mkdir(parents=True, exist_ok=True)
        path = self.episodes_dir / f"{when:%Y-%m-%d}.jsonl"
        data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")
        # One write under the mind lock: two replies of mine run at once (their supervisor's run_lock shared), and a
        # buffered write is free to send a long episode in pieces another's line could land between.
        with mind_lock(self.root):
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
            finally:
                os.close(fd)

    def write_self_model(self, text: str) -> None:
        _atomic_write(self.self_md, text.strip() + "\n")


_MIND_HELD = __import__("threading").local()


@contextlib.contextmanager
def mind_lock(root: Path):
    """My mind files are written one writer at a time, across my processes: two of my replies run at once (2026-12-14),
    and two rewrites of one file at once kept only the later one. Held only for the write itself."""
    if getattr(_MIND_HELD, "depth", 0):    # held already by this process: a second flock here would wait on itself
        _MIND_HELD.depth += 1
        try:
            yield
        finally:
            _MIND_HELD.depth -= 1
        return
    folder = Path(root) / ".tmp"
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / "mind-writes.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _MIND_HELD.depth = 1
        yield
    finally:
        _MIND_HELD.depth = 0
        os.close(fd)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise

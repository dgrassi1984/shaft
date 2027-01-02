"""Release notices written by SHAFT's developers for instances (docs/deploy.md).

The scheduler reads the shipped notices once at startup. Each instance gets the notices that concern it in
one inbox note per delivery. Decisions are kept under .supervisor/instance-notices/ so later restarts and
changes to grants do not repeat them. New instances start with all current notices already decided.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from . import archive_access, battery, core, jobs, mac_commands, reminders, ssh, version

DIRECTORY = Path(__file__).with_name("instance_notices")
FEATURES: dict[str, Callable[[str], bool]] = {
    "mail": lambda n: bool(core.mail_grants(n)),
    "calendar": lambda n: bool(core.calendar_grants(n)),
    "drive": lambda n: bool(core.gdrive_grants(n)),
    "chat": lambda n: bool(core.gchat_grants(n)),
    "messengers": lambda n: bool(core.messenger_grants(n)),
    "archive": lambda n: bool(archive_access.rights(n)),
    "meetings": lambda n: bool(core.meetings_grants(n)),
    "shortcuts": lambda n: bool(core.shortcut_grants(n)),
    "ssh": lambda n: bool(ssh.hosts(n)),
    "mac-commands": lambda n: bool(mac_commands.granted(n)),
    "claude-notes": lambda n: core.claude_notes(n),
    "reminders": lambda n: core.reminders_enabled(n),
    "event-threads": lambda n: core.event_threads_enabled(n),
    "location": lambda n: core.location_enabled(n),
    "apple-reminders": lambda n: bool(core.apple_reminders_grants(n)),
    "remarkable": lambda n: core.remarkable_enabled(n),
    "printing": lambda n: core.printing_enabled(n),
    "browser-act": lambda n: core.browser_tabs_settings(n)["act"],
    "browser-tabs": lambda n: core.browser_tabs_settings(n)["on"],
    "screen": lambda n: core.screen_settings(n)["on"],
    "folders": lambda n: bool(core.shared_folders(n)),
    # committed=True: the folder as it is. Asking git which plugins are committed answers "no jobs" while one is being
    # written or git is busy, and a notice's "not for it" is for good (Grok review).
    "jobs": lambda n: not jobs.jobs_off(n) and bool(jobs.declared(n, committed=True)[0]),
    "battery": lambda n: not battery.off_path(n).exists(),
}


@dataclass(frozen=True)
class Notice:
    id: str
    title: str
    uses: tuple[str, ...]
    after_template: bool
    body: str


def _parse(path: Path) -> Notice:
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md", path.name):
            raise ValueError("invalid notice file name")
        date.fromisoformat(path.name[:10])
        header, _, body = path.read_text().partition("\n\n")
        fields = {}
        for line in header.splitlines():
            key, sep, value = line.partition(":")
            if not sep or key not in ("Title", "For", "After") or key in fields:
                raise ValueError(f"invalid header: {line!r}")
            fields[key] = value.strip()
        if not fields.get("Title") or not body.strip():
            raise ValueError("missing Title or empty body")
        uses = tuple(f.strip() for f in fields["For"].split(",")) if "For" in fields else ()
        if unknown := set(uses) - FEATURES.keys():
            raise ValueError(f"unknown features: {', '.join(sorted(unknown))}")
        if "After" in fields and fields["After"] != "template":
            raise ValueError("After must be template")
        return Notice(path.stem, fields["Title"], uses, "After" in fields, body.strip())
    except (OSError, ValueError) as e:
        raise ValueError(f"{path.name}: {e}") from e


def _log(text: str) -> None:
    try:
        core.log(f"instance notices: {text}")
    except (Exception, SystemExit):
        pass   # a full or unwritable supervisor directory must not stop the scheduler or creation


def shipped(*, strict: bool = True) -> list[Notice]:
    """Read the shipped files, strictly for checks; runtime delivery skips individual bad files."""
    notices = []
    for path in sorted(DIRECTORY.iterdir()):
        try:
            notices.append(_parse(path))
        except ValueError as e:
            if strict:
                raise
            _log(str(e))
    return notices


def _path(name: str) -> Path:
    return core.SUP_DIR / "instance-notices" / f"{name}.json"


def _read(name: str) -> dict:
    path = _path(name)
    try:
        record = json.loads(path.read_text())
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return {}
    if not isinstance(record, dict):
        raise ValueError("notice record must be a JSON object")
    return record


def _write(name: str, record: dict) -> None:
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(record, f, indent=1)
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _decision(result: str, **extra) -> dict:
    return {"at": datetime.now().isoformat(timespec="seconds"), "result": result, **extra}


def baseline(name: str) -> None:
    """Before a new worktree appears, mark notices from before its creation."""
    try:
        _write(name, {n.id: _decision("before it existed") for n in shipped(strict=False)})
    except (Exception, SystemExit) as e:
        _log(f"{name}: baseline failed: {type(e).__name__}: {e}")


def discard_baseline(name: str) -> None:
    """A creation failed before leaving an instance. Remove its notice record."""
    path = _path(name)
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        _log(f"{name}: could not remove baseline: {e}")
    try:
        path.parent.rmdir()   # only if empty
    except OSError:
        pass


class Delivery:
    def __init__(self):
        self.notices = []
        self.label = "unknown"
        try:
            self.notices = shipped(strict=False)
            if self.notices:
                self.label = version.commit_describe(version.supervisor_commit())
        except (Exception, SystemExit) as e:
            _log(f"startup: {type(e).__name__}: {e}")
        self.settled: set[str] = set()
        self.pending: dict[str, dict] = {}
        self.errors: set[tuple[str, str]] = set()

    def tick(self, names, ready) -> None:
        if not self.notices:
            return
        # A deleted instance's unwritten record never reaches a new one of the same name (Grok review).
        self.settled &= set(names)
        self.pending = {n: r for n, r in self.pending.items() if n in names}
        for name in names:
            if name in self.settled:
                continue
            try:
                if name in self.pending:
                    _write(name, self.pending[name])
                    record = self.pending.pop(name)
                else:
                    record = _read(name)
                self._deliver(name, record, ready)
                if all(n.id in record for n in self.notices):
                    self.settled.add(name)
            except (Exception, SystemExit) as e:
                error = f"{type(e).__name__}: {e}"
                if (name, error) not in self.errors:
                    self.errors.add((name, error))
                    _log(f"{name}: {error}")

    def _deliver(self, name: str, record: dict, ready) -> None:
        sent, irrelevant = [], []
        template_ready = None
        try:
            for n in self.notices:
                if n.id in record:
                    continue
                if n.after_template:
                    if template_ready is None:
                        template_ready = ready(name) and version.instance(name)["template_behind"] == 0
                    if not template_ready:
                        continue
                if n.uses and not any(FEATURES[f](name) for f in n.uses):
                    irrelevant.append(n.id)
                    record[n.id] = _decision("not for it")
                else:
                    sent.append(n)
            if sent:
                if not (core.INSTANCES / name).is_dir():
                    raise FileNotFoundError(f"no instance folder for {name}")
                text = (f"SHAFT was updated ({self.label}).\n\n"
                        "These are the changes that concern you, written by SHAFT's developers for information.\n\n"
                        + "\n\n".join(f"## {n.title}\n\n{n.body}" for n in sent))

                def written(path: Path) -> None:
                    for n in sent:
                        record[n.id] = _decision("sent", file=path.name)

                reminders._to_inbox(name, text, topic="updates", on_written=written)
        finally:
            delivered = [n.id for n in sent if n.id in record]
            if delivered or irrelevant:
                self.pending[name] = record
                _log(f"{name}: sent {', '.join(delivered) or 'none'}; not for it: {', '.join(irrelevant) or 'none'}")
                _write(name, record)
                self.pending.pop(name)

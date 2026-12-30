"""Validate batches from paired apps and keep daily logs by local arrival date."""
from __future__ import annotations

import fcntl
import json
import math
import os
import re
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date

from . import core
from .core import knob, positive_int

DEFAULT, _ = knob(
    "SHAFT_UX_LOG", "0", lambda s: core.on_off({"0": "off", "1": "on"}.get(s, s)),
    "default interaction logging on paired apps that follow the server (0 off, 1 on)",
    group="Runs and conversations", services=("web",))
DAYS, _ = knob(
    "SHAFT_UX_LOG_DAYS", "180", positive_int, "number of local arrival days of app interaction logs to keep",
    group="Runs and conversations", services=("web",))

SURFACES = ("iphone", "ipad", "mac", "carplay")
KINDS = ("session", "screen", "control", "pointer", "compose", "wait", "request", "stall", "voice", "notice")
REQUIRED = {"s", "q", "t", "k", "n", "srf"}
OPTIONAL = {"scr", "at", "title", "ms", "f"}
BATCH_LIMIT = 500
RECENT_LIMIT = 256
_recent: OrderedDict[tuple, tuple[int, int]] = OrderedDict()
_pruned: tuple | None = None

NAME = re.compile(r"[A-Za-z0-9_.:/* -]{1,80}")
PLACE = re.compile(r"[A-Za-z0-9_+.-]+\.swift:[0-9]+( [A-Za-z0-9_(): ]{1,80})?")
FIELD = re.compile(r"[a-z][a-z0-9_]{0,23}")
WORD = re.compile(r"[A-Za-z0-9_.-]{1,40}")
SESSION = re.compile(r"[0-9a-f]{16}")
BATCH = re.compile(r"[A-Za-z0-9-]{1,64}")
VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
BUILD = re.compile(r"[0-9]{1,10}")
DAY_FILE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.jsonl")


def _matches(pattern: re.Pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _field_value(value) -> bool:
    return type(value) in (bool, int) or (type(value) is float and math.isfinite(value)) or _matches(WORD, value)


def valid_row(row) -> bool:
    if not isinstance(row, dict) or not REQUIRED <= row.keys() <= REQUIRED | OPTIONAL:
        return False
    if not (_matches(SESSION, row["s"]) and type(row["q"]) is int and row["q"] >= 0
            and type(row["t"]) is int and row["k"] in KINDS and _matches(NAME, row["n"])
            and row["srf"] in SURFACES):
        return False
    if "scr" in row and not _matches(NAME, row["scr"]):
        return False
    if "at" in row and not _matches(PLACE, row["at"]):
        return False
    if "title" in row:
        title = row["title"]
        if not isinstance(title, str) or not 1 <= len(title) <= 120 or not title.isprintable():
            return False
    if "ms" in row and not (type(row["ms"]) is int and 0 <= row["ms"] <= 86_400_000):
        return False
    if "f" in row:
        fields = row["f"]
        if not isinstance(fields, dict) or len(fields) > 12:
            return False
        if "late" in fields and (row["k"] != "wait" or row["n"] not in ("first_text", "reply")
                                 or type(fields["late"]) is not bool):
            return False
        return all(_matches(FIELD, key) and _field_value(value) for key, value in fields.items())
    return True


def _metadata(platform, version, build) -> bool:
    return platform in ("ios", "macos") and _matches(VERSION, version) and _matches(BUILD, build)


def _envelope(data: dict) -> tuple[str, dict, list]:
    if data.keys() != {"batch", "app", "events"} or not _matches(BATCH, data["batch"]):
        raise ValueError("Send a batch id, app metadata and events.")
    app, events = data["app"], data["events"]
    if (not isinstance(app, dict) or app.keys() != {"platform", "version", "build"}
            or not _metadata(app["platform"], app["version"], app["build"])):
        raise ValueError("Send app platform, version and build in their specified formats.")
    if not isinstance(events, list) or len(events) > BATCH_LIMIT:
        raise ValueError("Send an events list with at most 500 rows.")
    return data["batch"], {"p": app["platform"], "v": app["version"], "b": app["build"]}, events


@contextmanager
def _locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    fd = os.open(directory / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield os.fstat(fd)
    finally:
        os.close(fd)


def _day_files(directory):
    for path in directory.glob("*.jsonl"):
        if match := DAY_FILE.fullmatch(path.name):
            try:
                day = date.fromisoformat(match[1])
            except ValueError:
                continue
            yield day, path


def append(data: dict) -> tuple[int, int]:
    """Append a batch, returning kept and dropped counts. A retry gets the original counts."""
    global _pruned
    batch, metadata, events = _envelope(data)
    valid = [row for row in events if valid_row(row)]
    result = len(valid), len(events) - len(valid)
    directory = core.SUP_DIR / "ux"
    with _locked(directory) as lock:
        store = (directory, lock.st_dev, lock.st_ino)
        key = (*store, batch)
        if key in _recent:
            _recent.move_to_end(key)
            return _recent[key]
        if valid:
            today = date.today()
            if _pruned != (*store, today):
                for day, path in _day_files(directory):
                    if (today - day).days >= DAYS:
                        path.unlink(missing_ok=True)
                _pruned = (*store, today)
            fd = os.open(directory / f"{today}.jsonl", os.O_CREAT | os.O_APPEND | os.O_RDWR, 0o600)
            with os.fdopen(fd, "a+b") as output:
                os.fchmod(output.fileno(), 0o600)
                if output.tell():
                    output.seek(-1, os.SEEK_END)
                    if output.read(1) != b"\n":
                        # Isolate a torn line before appending a new batch.
                        output.write(b"\n")
                for row in valid:
                    output.write(json.dumps({**row, **metadata}, ensure_ascii=False, allow_nan=False).encode() + b"\n")
        _recent[key] = result
        if len(_recent) > RECENT_LIMIT:
            _recent.popitem(last=False)
    return result


def read(days: int = 7):
    """Yield the first copy of each event in the last N local arrival days, including today."""
    today = date.today()
    seen = set()
    for day, path in sorted(_day_files(core.SUP_DIR / "ux")):
        if not 0 <= (today - day).days < days:
            continue
        try:
            stream = path.open("rb")
        except FileNotFoundError:  # Clear or retention can remove a file after enumeration.
            continue
        with stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict) or not _metadata(row.get("p"), row.get("v"), row.get("b")):
                    continue
                if not valid_row({key: value for key, value in row.items() if key not in {"p", "v", "b"}}):
                    continue
                key = row["s"], row["q"]
                if key not in seen:
                    seen.add(key)
                    yield row


def clear() -> int:
    """Remove the daily log files. Keep the lock so other processes can still synchronize."""
    directory = core.SUP_DIR / "ux"
    if not directory.is_dir():
        return 0
    with _locked(directory):
        paths = list(_day_files(directory))
        for _, path in paths:
            path.unlink()
    return len(paths)

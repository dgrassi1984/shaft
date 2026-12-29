"""Rotate plain-text service logs. A verified archive reaches disk before the live log is shortened."""
from __future__ import annotations

import fcntl
import gzip
import os
import stat
import time
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from zlib import error as ZlibError

ROTATE_BYTES = 20 * 1024 * 1024
KEEP_BYTES = 1024 * 1024
LATE_WRITE_S = 0.2


@contextmanager
def _lock(path: Path, kind: str, mode: int):
    fd = os.open(path.with_name(f".{path.name}.{kind}.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, mode)
        yield
    finally:
        os.close(fd)


def append_lock(path: Path, *, shared: bool = False):
    return _lock(path, "append", fcntl.LOCK_SH if shared else fcntl.LOCK_EX)


def maintenance(path: Path, *, blocking: bool = True):
    # Serializes rotation with delete, without blocking appends while either compresses an archive.
    return _lock(path, "maintenance", fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))


def oversized(path: Path) -> bool:
    try:
        return path.stat().st_size > ROTATE_BYTES
    except FileNotFoundError:
        return False


def archives(path: Path) -> list[Path]:
    return sorted((path.parent / "log-archive").glob(f"{path.stem}-*.log.gz"), reverse=True)


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(f, data: bytes | memoryview, mode: int, *, compressed: bool = False) -> None:
    os.fchmod(f.fileno(), mode)
    if compressed:
        with gzip.GzipFile(filename="", fileobj=f, mode="wb", compresslevel=1) as gz:
            gz.write(data)
    else:
        f.write(data)
    f.flush()
    os.fsync(f.fileno())
    if compressed:
        f.seek(0)
        chunk_size = 1024 * 1024
        with gzip.GzipFile(fileobj=f, mode="rb") as gz:
            for start in range(0, len(data), chunk_size):
                if gz.read(chunk_size) != data[start:start + chunk_size]:
                    raise OSError("log archive failed verification")
            if gz.read(1):
                raise OSError("log archive failed verification")


def replace_archive(path: Path, data: bytes, mode: int) -> None:
    """Replace a log archive after instance deletion has filtered it."""
    stage = path.parent / ".broker.log.rotate"   # the next delete or rotation clears an interrupted write
    try:
        stage.unlink(missing_ok=True)
        with open(stage, "x+b", opener=_private) as out:
            _write(out, data, mode, compressed=True)
        os.replace(stage, path)
        _sync_dir(path.parent)
    finally:
        stage.unlink(missing_ok=True)


def _identity(st: os.stat_result) -> tuple:
    return st.st_dev, st.st_ino


def _version(st: os.stat_result) -> tuple:
    return (*_identity(st), st.st_size, st.st_mtime_ns)


def discard_staging(path: Path) -> None:
    """Remove copies left if rotation stopped before cleaning up."""
    (path.parent / "log-archive" / f".{path.name}.rotate").unlink(missing_ok=True)
    path.with_name(f".{path.name}.trim").unlink(missing_ok=True)


def rotate(path: Path, *, can_trim=None) -> None:
    """Rotate under the caller's maintenance lock. Only complete lines enter the archive."""
    if not oversized(path):
        return
    with path.open("rb") as live:
        before = os.fstat(live.fileno())
        prefix = live.read(max(0, before.st_size - KEEP_BYTES))
    end = prefix.rfind(b"\n") + 1
    if not end:
        return
    folder = path.parent / "log-archive"
    folder.mkdir(mode=0o700, exist_ok=True)
    stage = folder / f".{path.name}.rotate"
    trimmed = path.with_name(f".{path.name}.trim")
    unused = None   # the archive while the live file still holds its lines: a failure here must not leave both
    try:
        stage.unlink(missing_ok=True)
        trimmed.unlink(missing_ok=True)
        with open(stage, "x+b", opener=_private) as out:
            _write(out, memoryview(prefix)[:end], 0o600, compressed=True)
        with append_lock(path), path.open("rb") as live:
            current = os.fstat(live.fileno())
            if _identity(current) != _identity(before) or current.st_size < before.st_size:
                return
            live.seek(end)
            tail = live.read(current.st_size - end)
            with open(trimmed, "xb", opener=_private) as out:
                _write(out, tail, stat.S_IMODE(current.st_mode))
            if _version(path.stat()) != _version(current):
                return
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            archive = folder / f"{path.stem}-{stamp}.log.gz"
            os.link(stage, archive)
            unused = archive
            _sync_dir(folder)
            _sync_dir(path.parent)
            # Look again after syncing, for older brokers that still append without the lock.
            if (can_trim is not None and not can_trim()) or _version(path.stat()) != _version(current):
                return
            os.replace(trimmed, path)
            unused = None
            _keep_late_lines(live, current.st_size, path)
            _sync_dir(path.parent)
    finally:
        if unused is not None:
            unused.unlink(missing_ok=True)
        stage.unlink(missing_ok=True)
        trimmed.unlink(missing_ok=True)


def _keep_late_lines(replaced, size: int, path: Path) -> None:
    """Carry over what a writer without the lock (a process still on older code) added to the replaced file: it opened
    the file just before the replacement, and writes one line and closes."""
    for _ in range(4):
        replaced.seek(size)
        if late := replaced.read():
            with path.open("ab") as live:
                live.write(late)
            size += len(late)
        time.sleep(LATE_WRITE_S / 4)


def _private(path, flags):
    return os.open(path, flags, 0o600)


def _tail(f, size: int | None) -> str:
    if size is not None:
        end = f.seek(0, os.SEEK_END)
        if end > size:
            f.seek(end - size - 1)
            if f.read(1) != b"\n":
                f.readline()
        else:
            f.seek(0)
    return f.read().decode(errors="replace")


def recent(path: Path, limit: int, keep, *, tail_bytes: int | None = None, since: str = "") -> list[str]:
    """The last `limit` lines `keep` accepts, oldest first, reading back into the archives only while more are wanted.
    With `since` (a line's own "YYYY-MM-DD HH:MM:SS"), nothing older is looked for: a file that starts before it is
    the last one read."""
    def read(text: str, count: int) -> tuple[list[str], bool]:
        lines = [line for line in text.splitlines() if line.strip()]
        first = next((line[1:20] for line in lines if line.startswith("[")), "")
        rows = [line for line in lines if keep(line)][-count:]
        return rows, len(rows) == count or bool(since and first and first < since)

    rows, enough = [], False
    with suppress(OSError):
        with path.open("rb") as live:
            rows, enough = read(_tail(live, tail_bytes), limit)
    if enough or not (path.parent / "log-archive").is_dir():
        return rows
    try:
        with append_lock(path, shared=True):   # the live file and the list of archives from the same moment
            with path.open("rb") as live:
                files = archives(path)
                if not files:
                    return rows
                text = _tail(live, None)
    except OSError:
        return rows
    rows, enough = read(text, limit)
    for archive in files:
        if enough:
            break
        with suppress(OSError, EOFError, ZlibError):
            with gzip.open(archive, "rt", errors="replace") as f:
                older, enough = read(f.read(), limit - len(rows))
                rows = older + rows
    return rows

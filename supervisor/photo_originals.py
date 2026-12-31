"""Full-size copies of photos the operator already sent."""
from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
import stat
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

from . import core, messages, photo_location, vision

RETENTION_DAYS = 30
_BATCHES = Path("attachments/from-operator")
_BATCH = re.compile(r"[0-9]{8}-[0-9]{6}")
_STAMP = "%Y%m%d-%H%M%S"


def _original_rel(rel: str) -> Path | None:
    light = Path(rel)
    if len(light.parts) != 4 or light.parts[:2] != _BATCHES.parts or light.name == "..":
        return None
    if not _BATCH.fullmatch(light.parent.name):
        return None
    return light.parent / "original" / light.name


def original_of(root: Path, rel: str) -> Path | None:
    """Find a regular original through no links. Read it with safe_read_bytes under root."""
    original = _original_rel(rel)
    if original is not None and core.file_stamp(root, str(original)) is not None:
        return root / original
    return None


def store(name: str, path: str, data: bytes) -> None:
    """Store beside the light copy. FileNotFoundError or UnsafePath means the attachment is unavailable."""
    root = core.INSTANCES / name
    try:
        rel = (core.PROJECT / path).relative_to(root)
    except ValueError:
        raise FileNotFoundError from None
    original = _original_rel(str(rel))
    if original is None:
        raise FileNotFoundError
    light = core.safe_read_bytes(root, str(rel), limit=messages.ATTACH_MAX_BYTES)
    if not vision.sniff(light):
        raise ValueError("The attachment is not an image.")
    if original_of(root, str(rel)) is not None:
        return
    if not core.location_enabled(name):
        data = photo_location.without_location(data, str(original))
    fd = core.dir_beneath(root, original.parent.parts, make=True)
    staged = ".upload-" + secrets.token_hex(16)
    try:
        core.safe_write_bytes(root, str(original.with_name(staged)), data, exclusive=True)
        try:
            os.link(staged, original.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            # Another upload won. A directory or symlink in the target's place does not count.
            if original_of(root, str(rel)) is None:
                raise FileNotFoundError from None
    finally:
        try:
            with suppress(FileNotFoundError):
                os.unlink(staged, dir_fd=fd)
        finally:
            os.close(fd)


def prune(root: Path, now: datetime) -> None:
    cutoff = now - timedelta(days=RETENTION_DAYS)
    for batch in core.list_beneath(root, str(_BATCHES)):
        if not _BATCH.fullmatch(batch):
            continue
        try:
            stamp = datetime.strptime(batch, _STAMP)
        except ValueError:
            continue
        if stamp > cutoff:
            continue
        try:
            _prune_batch(root, _BATCHES / batch)
        except (FileNotFoundError, core.UnsafePath):
            continue
        except OSError as e:
            core.log(f"{root.name}: photo original retention failed for {batch}: {e}")


def _prune_batch(root: Path, batch: Path) -> None:
    fd = core.dir_beneath(root, (*batch.parts, "original"))
    try:
        for name in os.listdir(fd):
            with suppress(FileNotFoundError):
                if stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    os.unlink(name, dir_fd=fd)
    finally:
        os.close(fd)
    parent = core.dir_beneath(root, batch.parts)
    try:
        os.rmdir("original", dir_fd=parent)
    except OSError as e:
        if e.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
            raise
    finally:
        os.close(parent)


def prune_daily(now: datetime | None = None) -> None:
    """Claim the day's pass before pruning, including across scheduler restarts."""
    now = now or datetime.now()
    day = now.date().isoformat()
    with (core.SUP_DIR / "photo-originals-pruned").open("a+") as stamp:
        fcntl.flock(stamp, fcntl.LOCK_EX)
        stamp.seek(0)
        if stamp.read().strip() == day:
            return
        stamp.seek(0)
        stamp.truncate()
        stamp.write(day + "\n")
        stamp.flush()
    for name in core.instance_names():
        try:
            prune(core.INSTANCES / name, now)
        except OSError as e:
            core.log(f"{name}: photo original retention failed: {e}")

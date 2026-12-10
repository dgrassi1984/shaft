"""The native devices' shared mailbox key, stored beside devices.json."""
from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

FILENAME = "mailbox-key.json"


@contextlib.contextmanager
def device_lock(directory: Path):
    """Serialize device writes and key issue/rotation across the web service and CLI."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "devices.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_key(path: Path) -> dict[str, str] | None:
    try:
        with path.open() as f:
            data = json.load(f)
        key_id, key = data["id"], data["key"]
        if re.fullmatch(r"[0-9a-f]{8}", key_id) and len(base64.b64decode(key, validate=True)) == 32:
            return {"id": key_id, "key": key}
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError("Invalid mailbox key file.")


def key_for(path: Path) -> dict[str, str]:
    """Read or create the shared key while holding device_lock."""
    return read_key(path) or _replace_key(path)


def rotate(path: Path) -> None:
    """Replace an issued key while holding device_lock."""
    if current := read_key(path):
        _replace_key(path, current["id"])


def _replace_key(path: Path, previous_id: str = "") -> dict[str, str]:
    key_id = secrets.token_hex(4)
    while key_id == previous_id:
        key_id = secrets.token_hex(4)
    data = {"id": key_id, "key": base64.b64encode(secrets.token_bytes(32)).decode("ascii")}
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".mailbox-key-")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return data

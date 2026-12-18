"""The operator's display names, stored together for artifacts and documents."""
import json
import os
import threading
from pathlib import Path

from . import core

# Keep the original file and artifact ids; documents use the same ids as sidebar pins.
_names_lock = threading.RLock()
_names_cache: tuple[tuple, dict[str, str]] | None = None


def _names_path() -> Path:
    return core.SUP_DIR / "web" / "artifact-names.json"


def names() -> dict[str, str]:
    """Every name given, sidebar id -> title; read again only when the file changed. An unreadable file names
    nothing (the instance's titles show), and says so in the log."""
    global _names_cache
    path = _names_path()
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}
    key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    if _names_cache and _names_cache[0] == key:
        return _names_cache[1]
    try:
        data = json.loads(path.read_text())
        names = data.get("names") if isinstance(data, dict) else None
        if not isinstance(names, dict):
            raise ValueError("no names object")
        names = {k: v for k, v in names.items() if isinstance(k, str) and isinstance(v, str) and v}
    except (OSError, ValueError) as e:
        core.log(f"display names: {path} cannot be read ({e}): the instances' own titles show")
        return {}
    _names_cache = (key, names)
    return names


def set_title(key: str, title: str) -> None:
    """Store the operator's name for a sidebar id ("" forgets it)."""
    global _names_cache
    with _names_lock:
        stored = dict(names())
        if title:
            stored[key] = title
        elif stored.pop(key, None) is None:
            return
        path = _names_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
        try:
            with open(tmp, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
                json.dump({"names": stored}, f)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        _names_cache = None

"""The operator's last seen artifact and document versions, shared by every device."""
import json
import time
from pathlib import Path

from . import core, order

_baseline_retry: dict[Path, float] = {}     # marks file -> when to try its baseline again (by file, not by name: two
                                             # stores in one process, as the tests have, never hold each other back)


class Missing(order.Missing):
    """The page is no longer there."""


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise order.Refused("invalid instance name")
    return core.SUP_DIR / "web" / "page-seen" / f"{name}.json"


def baseline(name: str) -> dict | None:
    """Read the marks, taking the first inventory even when it is empty."""
    from . import artifacts, docs
    with order._lock:
        path = _path(name)
        try:
            data = json.loads(path.read_text())
            if (not isinstance(data, dict) or set(data) != {"artifacts", "docs"}
                    or not all(isinstance(m, dict) and all(isinstance(v, str) for v in m.values())
                               for m in data.values())):
                raise ValueError("invalid page marks")
            _baseline_retry.pop(path, None)
            return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            core.log(f"{name}: unreadable page marks: {e}")
        if time.monotonic() < _baseline_retry.get(path, 0):
            return None
        try:
            data = {"artifacts": artifacts.snapshot(name), "docs": docs.snapshot(name)}
            order._write(path, data)
        except (Exception, SystemExit) as e:
            _baseline_retry[path] = time.monotonic() + 60
            core.log(f"{name}: could not baseline page marks: {e}")
            return None
        _baseline_retry.pop(path, None)
        return data


def changed(name: str, kind: str, item: str, version: str) -> bool:
    data = baseline(name)
    return data is not None and data[kind].get(item) != version


def listing(name: str, kind: str, rows: list[dict]) -> list[dict]:
    data = baseline(name)
    key, version = ("slug", "version") if kind == "artifacts" else ("path", "sha")
    return [{**row, "changed": data is not None and data[kind].get(row[key]) != row[version]} for row in rows]


def mark(name: str, kind: str, item: str, version: str) -> bool:
    from . import artifacts, docs
    with order._lock:
        data = baseline(name)
        if kind == "artifacts":
            if not artifacts.SLUG.fullmatch(item):
                raise order.Refused("invalid artifact name")
            found = artifacts.summary(name, item)
            current = found["version"] if found else None
        elif kind == "docs":
            current = docs.digest(name, item)
        else:
            raise order.Refused("invalid page kind")
        if current is None:
            raise Missing(f"{item} is not there (any more).")
        if data is None or current != version:
            return False
        if data[kind].get(item) != version:
            data[kind][item] = version
            order._write(_path(name), data)
        return True


def operator_saved(name: str, kind: str, item: str, version: str) -> None:
    """A concurrent instance write may have already replaced the operator's version."""
    from . import docs
    try:
        mark(name, kind, item, version)
    except (order.Refused, docs.Refused, OSError, SystemExit) as e:
        core.log(f"{name}: could not mark saved page {item}: {e}")


def forget(name: str, kind: str, item: str) -> None:
    with order._lock:
        data = baseline(name)
        if data is not None and item in data[kind]:
            del data[kind][item]
            order._write(_path(name), data)

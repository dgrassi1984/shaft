"""The operator's last seen artifact and document versions, shared by every device."""
import json
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import core, order

_baseline_retry: dict[Path, float] = {}     # marks file -> when to try its baseline again (by file, not by name: two
                                             # stores in one process, as the tests have, never hold each other back)


# Recently imported Word versions, for the reply's fallback snapshot comparison.
_import_lock = threading.Lock()
_imported: OrderedDict[tuple, None] = OrderedDict()
MAX_IMPORTS = 256


def record_import(name: str, slug: str, version: str) -> None:
    key = (_path(name), slug, version)
    with _import_lock:
        _imported[key] = None
        _imported.move_to_end(key)
        while len(_imported) > MAX_IMPORTS:
            _imported.popitem(last=False)


def forget_import(name: str, slug: str, version: str) -> None:
    with _import_lock:
        _imported.pop((_path(name), slug, version), None)


def imported(name: str, slug: str, version: str) -> bool:
    with _import_lock:
        return (_path(name), slug, version) in _imported


class Missing(order.Missing):
    """The page is no longer there."""


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise order.Refused("invalid instance name")
    return core.SUP_DIR / "web" / "page-seen" / f"{name}.json"


def _read(name: str) -> dict:
    data = json.loads(_path(name).read_text())
    kinds = {"artifacts", "docs"}

    def valid(marks):
        return (isinstance(marks, dict) and set(marks) == kinds
                and all(isinstance(m, dict) and all(isinstance(v, str) for v in m.values())
                        for m in marks.values()))

    if (not isinstance(data, dict) or set(data) - kinds - {"opened"}
            or not valid({k: v for k, v in data.items() if k != "opened"})
            or ("opened" in data and not valid(data["opened"]))):
        raise ValueError("invalid page marks")
    return data


def openings(name: str) -> dict:
    """Explicit openings only. Atomic replacement lets readers skip the lock and the inventory."""
    try:
        return _read(name).get("opened", {})
    except FileNotFoundError:
        return {}


def baseline(name: str) -> dict | None:
    """Read the marks, taking the first inventory even when it is empty."""
    from . import artifacts, docs
    with order._lock:
        path = _path(name)
        try:
            data = _read(name)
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
    return _mark(name, kind, item, version, saved=False)


def _mark(name: str, kind: str, item: str, version: str, *, saved: bool) -> bool:
    from . import artifacts, docs
    with order._lock:
        data = baseline(name)
        if kind == "artifacts":
            if not artifacts.SLUG.fullmatch(item):
                raise order.Refused("invalid artifact name")
            found = artifacts.summary(name, item)
            current = found["version"] if found else None
        elif kind == "docs":
            item = docs.nfc(item)
            current = docs.digest(name, item)
        else:
            raise order.Refused("invalid page kind")
        if current is None:
            raise Missing(f"{item} is not there (any more).")
        if data is None:
            return False
        opened = data.setdefault("opened", {"artifacts": {}, "docs": {}})
        if current != version:
            # A successful save saw that version even if the instance has since changed the page.
            # A newer explicit opening of the current version takes precedence.
            if saved and opened[kind].get(item) not in (current, version):
                opened[kind][item] = version
                order._write(_path(name), data)
            return False
        if data[kind].get(item) != version or opened[kind].get(item) != version:
            data[kind][item] = version
            opened[kind][item] = version
            order._write(_path(name), data)
        return True


def operator_saved(name: str, kind: str, item: str, version: str) -> None:
    """A concurrent instance write may have already replaced the operator's version."""
    from . import docs
    try:
        _mark(name, kind, item, version, saved=True)
    except (order.Refused, docs.Refused, OSError, SystemExit) as e:
        core.log(f"{name}: could not mark saved page {item}: {e}")


def forget(name: str, kind: str, item: str) -> None:
    with order._lock:
        data = baseline(name)
        if data is not None:
            opened = data.get("opened", {}).get(kind, {})
            if item in data[kind] or item in opened:
                data[kind].pop(item, None)
                opened.pop(item, None)
                order._write(_path(name), data)

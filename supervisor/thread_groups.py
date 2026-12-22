"""The operator's custom groups and thread memberships, shared by every device."""
import json
import secrets
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from . import core, web_chat
from .order import _write

_lock = threading.RLock()
_RESERVED = {"main", "pinned", "topics", "meetings", "reminders", "older", "archive", "archived", "archived threads"}
_GONE = "That group no longer exists: it may have been deleted on another device."


class Refused(ValueError):
    """Explain why a group change cannot apply."""


class Missing(Refused):
    """The thread or group being changed does not exist here."""


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise Refused("invalid instance name")
    return core.SUP_DIR / "web" / "thread-groups" / f"{name}.json"


def _valid(data) -> bool:
    if not (isinstance(data, dict) and type(data.get("rev")) is int and data["rev"] >= 0
            and isinstance(data.get("groups"), list) and isinstance(data.get("of"), dict)):
        return False
    rows = data["groups"]
    return (all(isinstance(g, dict) and isinstance(g.get("id"), str) and isinstance(g.get("name"), str)
                for g in rows)
            and len({g["id"] for g in rows}) == len(rows)
            and all(isinstance(cid, str) and isinstance(gid, str) for cid, gid in data["of"].items()))


def _read(path: Path, *, strict: bool = False) -> dict:
    try:
        data = json.loads(path.read_text())
        if _valid(data):
            return data
    except FileNotFoundError:
        return {"rev": 0, "groups": [], "of": {}}
    except (OSError, ValueError):
        pass
    if strict:
        raise Refused(f"Cannot read thread groups in {path}.")
    return {"rev": 0, "groups": [], "of": {}}


@contextmanager
def _edit(name: str, cid: str | None = None):
    path = _path(name)
    with web_chat._inst_lock(name):
        data = _read(path, strict=True)
        # Visibility may read pins. Check before taking the group lock, since order.move_thread reads groups.
        if cid is not None:
            _own_thread(name, cid)
        with _lock:
            before = json.dumps(data)
            yield data
            if json.dumps(data) != before:
                data["rev"] += 1
                _write(path, data)


def groups(name: str) -> list[dict]:
    with _lock:
        return _read(_path(name))["groups"]


def of(name: str) -> dict[str, str]:
    with _lock:
        data = _read(_path(name))
        ids = {g["id"] for g in data["groups"]}
        return {cid: gid for cid, gid in data["of"].items() if gid in ids}


def rev(name: str) -> int:
    with _lock:
        return _read(_path(name))["rev"]


def _key(title: str) -> str:
    return unicodedata.normalize("NFC", title).casefold()


def _title(data: dict, title: str, gid: str | None = None) -> str:
    title = " ".join(title.split())
    if not 1 <= len(title) <= 60:
        raise Refused("A group name must have 1–60 characters.")
    try:
        title.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("A group name must be valid UTF-8.") from None
    if any(unicodedata.category(c) == "Cc" for c in title):
        raise Refused("A group name cannot contain control characters.")
    key = _key(title)
    if key in _RESERVED:
        raise Refused("That group name is reserved.")
    if any(g["id"] != gid and _key(g["name"]) == key for g in data["groups"]):
        raise Refused("A group with that name already exists.")
    return title


def _group(data: dict, gid: str, *, destination: bool = False) -> dict:
    for group in data["groups"]:
        if group["id"] == gid:
            return group
    if destination:
        raise Refused(_GONE)
    raise Missing(_GONE)


def _own_thread(name: str, cid: str) -> None:
    from . import event_threads
    chat = web_chat.load(cid)
    if not chat or chat.get("instance") != name or web_chat.is_from(chat):
        raise Missing(f"{name} has no thread {cid}.")
    if cid in event_threads.hidden_threads(name, [chat]):
        raise Missing(f"{name} has no thread {cid}.")


def create(name: str, title: str, cid: str | None = None) -> dict:
    with _edit(name, cid) as data:
        group = {"id": "grp-" + secrets.token_hex(8), "name": _title(data, title)}
        data["groups"].append(group)
        if cid is not None:
            data["of"][cid] = group["id"]
    return group


def rename(name: str, gid: str, title: str) -> None:
    with _edit(name) as data:
        group = _group(data, gid)
        group["name"] = _title(data, title, gid)


def move(name: str, gid: str, after: str | None) -> None:
    with _edit(name) as data:
        group = _group(data, gid)
        if after == gid:
            return
        anchor = _group(data, after, destination=True) if after is not None else None
        rows = data["groups"]
        rows.remove(group)
        rows.insert(rows.index(anchor) + 1 if anchor is not None else 0, group)


def delete(name: str, gid: str) -> None:
    from . import group_context, work_groups
    with _edit(name) as data:
        group = _group(data, gid)
        try:
            group_context.forget(name, gid)
        except group_context.Refused as e:
            raise Refused(str(e)) from None
        data["groups"].remove(group)
        data["of"] = {cid: group for cid, group in data["of"].items() if group != gid}
    work_groups.forget(name, gid)


def assign(name: str, cid: str, gid: str | None) -> None:
    with _edit(name, cid) as data:
        if gid is None:
            data["of"].pop(cid, None)
        else:
            _group(data, gid, destination=True)
            data["of"][cid] = gid


def _require_group(name: str, gid: str) -> None:
    with _lock:
        _group(_read(_path(name), strict=True), gid, destination=True)


def _assign_new(name: str, cid: str, gid: str) -> None:
    """The instance lock is held and the new thread has yet to be saved."""
    with _edit(name) as data:
        _group(data, gid, destination=True)
        data["of"][cid] = gid


def _unassign_new(name: str, cid: str) -> None:
    """Undo the membership of a new thread that could not be saved."""
    with _edit(name) as data:
        data["of"].pop(cid, None)

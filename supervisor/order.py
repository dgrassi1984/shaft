"""Persist the operator's sidebar order: instances by hand, pinned threads, the other threads (by last update until the
operator moves one by hand) and pinned artifacts."""
import json
import os
import threading
from pathlib import Path

from . import core

_lock = threading.RLock()


class Refused(ValueError):
    """Explain why a stale or invalid move cannot apply."""


class Missing(Refused):
    """What was named does not exist (an artifact or a thread to pin)."""


def _thread_pins_path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise Refused("invalid instance name")
    return core.SUP_DIR / "web" / "thread-pins" / f"{name}.json"


def _instance_path() -> Path:
    return core.SUP_DIR / "web" / "instance-order.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        if (isinstance(data, dict) and type(data.get("rev")) is int and data["rev"] >= 0
                and isinstance(data.get("ids"), list) and all(isinstance(i, str) for i in data["ids"])):
            return {"rev": data["rev"], "ids": list(dict.fromkeys(data["ids"]))}
    except (OSError, ValueError):
        pass
    return {"rev": 0, "ids": []}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    try:
        with open(tmp, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
            json.dump(data, f)
        tmp.chmod(0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _ordered(stored: list[str], ids: list[str]) -> list[str]:
    known = set(ids)
    kept = [i for i in stored if i in known]
    recorded = set(stored)
    return kept + [i for i in ids if i not in recorded]


def _thread_order_path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise Refused("invalid instance name")
    return core.SUP_DIR / "web" / "thread-order" / f"{name}.json"


def _rest(stored: list[str], rest: list[dict]) -> list[dict]:
    """The movable threads (`rest`, by last update, newest first) in the operator's hand order `stored`: the threads it
    does not record yet (new since the last move, unpinned or past their event) on top by last update, then the
    recorded ones as they were placed. No hand order (`stored` empty): by last update."""
    if not stored:
        return rest
    known = set(stored)
    by_id = {c["id"]: c for c in rest}
    return [c for c in rest if c["id"] not in known] + [by_id[i] for i in stored if i in by_id]


def threads(name: str, open_chats: list[dict], updated: dict[str, str], events: dict[str, dict] | None = None) -> list[dict]:
    """An instance's open threads as every device lists them: the pinned ones first, the last pinned on top, then the
    threads of upcoming calendar events (`events`, per id: event_threads.index) by start, then the others by when they
    last moved (`updated`, per id; set on each row), newest first, or in the order the operator dragged them into once
    he moved one, new threads on top (2026-12-03: threads were hand-ordered; the operator asked for pins and the rest by
    last update; 2026-12-04: event threads; 2026-12-04: the rest can be moved by hand again, "Sort by Last Update"
    goes back). Each comes back with `pinned`, `movable` (it can be moved by hand: one of the others) and, for an event
    thread, `event`."""
    from .event_threads import upcoming
    with _lock:
        pins = _read(_thread_pins_path(name))["ids"]
        stored = _read(_thread_order_path(name))["ids"]
    events = events or {}
    rows = {c["id"]: {**c, "updated": updated.get(c["id"]) or c.get("created", ""),
                      **({"event": events[c["id"]]} if c["id"] in events else {})} for c in open_chats}
    top = [{**rows[i], "pinned": True, "movable": False} for i in pins if i in rows]
    unpinned = [c for c in rows.values() if c["id"] not in set(pins)]
    ahead = {c["id"] for c in unpinned if upcoming(c.get("event"))}       # read once: an event may end meanwhile
    soon = sorted((c for c in unpinned if c["id"] in ahead), key=lambda c: (c["event"]["start"], c["id"]))
    rest = sorted((c for c in unpinned if c["id"] not in ahead),
                  key=lambda c: (c["updated"], c.get("created", ""), c["id"]), reverse=True)
    return (top + [{**c, "pinned": False, "movable": False} for c in soon]
            + [{**c, "pinned": False, "movable": True} for c in _rest(stored, rest)])


def hand_ordered(name: str) -> bool:
    """The operator moved one of the instance's unpinned threads by hand since it last sorted them by last update."""
    with _lock:
        return bool(_read(_thread_order_path(name))["ids"])


def move_thread(name: str, cid: str, after: str | None) -> dict:
    """Move one of the instance's movable threads (unpinned, no upcoming event) right below `after`, or to the top of
    them (`after` None, or a thread above them: pinned or of an upcoming event), for every device. The first move
    records the order on screen, so the others keep their places; from then on new threads come on top and activity
    no longer moves a thread."""
    from . import web_chat
    path = _thread_order_path(name)
    with web_chat._inst_lock(name), _lock:
        listed = web_chat.threads(name)
        movable = [c["id"] for c in listed if c["movable"]]
        if cid not in movable:
            if any(c["id"] == cid for c in listed):
                raise Refused("a pinned thread or one of an upcoming event is not moved by hand: unpin it first")
            raise Missing(f"{name} has no open thread {cid}.")
        if after is not None and after not in movable:
            if not any(c["id"] == after for c in listed):
                raise Refused("the thread to move it below is not open any more")
            after = None
        data = _read(path)
        if after == cid:
            return data
        moved = [i for i in movable if i != cid]
        moved.insert(moved.index(after) + 1 if after is not None else 0, cid)
        if moved == movable:                    # in place already: no move, and no switch to hand order
            return data
        # A recorded thread that is open but not movable now (pinned, or of an event again) keeps its recorded place,
        # right below the one it followed, for when it is movable again.
        open_ids = {c["id"] for c in listed}
        for at, i in enumerate(data["ids"]):
            if i in open_ids and i not in moved:
                above = next((j for j in reversed(data["ids"][:at]) if j in moved), None)
                moved.insert(moved.index(above) + 1 if above is not None else 0, i)
        if moved == data["ids"]:
            return data
        out = {"rev": data["rev"] + 1, "ids": moved}
        _write(path, out)
        return out


def sort_threads_by_update(name: str) -> dict:
    """Forget the hand order: the unpinned threads are listed by last update again, newest first."""
    from . import web_chat
    path = _thread_order_path(name)
    with web_chat._inst_lock(name), _lock:
        data = _read(path)
        if not data["ids"]:
            return data
        out = {"rev": data["rev"] + 1, "ids": []}
        _write(path, out)
        return out


def thread_order_rev(name: str) -> int:
    """Expose the hand order's counter for content revision hashes."""
    with _lock:
        return _read(_thread_order_path(name))["rev"]


def _open(name: str) -> list[dict]:
    from . import web_chat
    return [c for c in web_chat._all_chats(name) if not web_chat.is_from(c) and c.get("state") != "ended"]


def set_thread_pin(name: str, cid: str, on: bool) -> dict:
    """Pin a thread (to the top of its instance's threads) or unpin it, for every device; either is idempotent. Only an
    open thread can be pinned; pins of threads closed since are dropped as the list is written. Main is the instance's
    own row, always above its threads: it has no pin."""
    from . import event_threads, web_chat
    path = _thread_pins_path(name)
    with web_chat._inst_lock(name), _lock:
        if cid in ("from", "current", ""):
            raise Refused("the main conversation is the instance's own row: it cannot be pinned")
        open_ids = {c["id"] for c in _open(name)}
        if on and cid not in open_ids:
            raise Missing(f"{name} has no open thread {cid}.")
        data = _read(path)
        ids = [i for i in data["ids"] if i in open_ids]
        if on and cid not in ids:
            ids.insert(0, cid)                  # pinned again (another device): it keeps its place
        elif not on:
            ids = [i for i in ids if i != cid]
        out = data
        if ids != data["ids"]:
            out = {"rev": data["rev"] + 1, "ids": ids}
            _write(path, out)
    if on or cid in data["ids"]:
        event_threads.reveal_pin(name, cid)
    return out


def _move(path: Path, ids: list[str], cid: str, after: str | None) -> dict:
    data = _read(path)
    if cid not in ids:
        raise Refused("that item is not open or no longer exists")
    if cid == after:
        return {"rev": data["rev"], "ids": ids}
    moved = [i for i in ids if i != cid]
    moved.insert(moved.index(after) + 1 if after in moved else 0, cid)
    out = {"rev": data["rev"] + 1, "ids": moved}
    _write(path, out)
    return out


def instances(names: list[str]) -> list[str]:
    """Append new instances without disturbing the operator's existing order."""
    with _lock:
        path = _instance_path()
        data = _read(path)
        recorded = set(data["ids"])
        unseen = list(dict.fromkeys(n for n in names if n not in recorded))
        if unseen:
            # The first inventory is the baseline; later additions advance its revision.
            data = {"rev": data["rev"] + bool(data["ids"]), "ids": data["ids"] + unseen}
            _write(path, data)
        return _ordered(data["ids"], names)


def move_instance(name: str, after: str | None) -> dict:
    """Apply moves to current names so removed instances cannot return."""
    with _lock:
        return _move(_instance_path(), instances(core.instance_names()), name, after)


def pinned_threads(name: str) -> list[str]:
    """The ids of the instance's pinned threads, the last pinned first."""
    with _lock:
        return _read(_thread_pins_path(name))["ids"]


def thread_pins_rev(name: str) -> int:
    """Expose the pins' counter for content revision hashes."""
    with _lock:
        return _read(_thread_pins_path(name))["rev"]


def instance_rev() -> int:
    """Let clients discard stale instance order responses."""
    with _lock:
        return _read(_instance_path())["rev"]


# -- artifacts and documents pinned to the sidebar ----------------------------------------------------------------------
# One list for every device (web rail, apps' sidebars), as the thread pins are, the last pinned first: "instance/slug"
# for an artifact, "instance/doc:path" for a document in notes/docs/ (":" is never in a slug, artifacts.SLUG). The file
# keeps its first name: it held only artifacts until documents could be pinned too.
DOC = "doc:"


def _pins_path() -> Path:
    return core.SUP_DIR / "web" / "artifact-pins.json"


def _pin_id(name: str, slug: str) -> str:
    from . import artifacts
    if not core.NAME_RE.fullmatch(name):
        raise Refused("invalid instance name")
    if not artifacts.SLUG.fullmatch(slug or ""):
        raise Refused("invalid artifact name: one folder in notes/artifacts/")
    return f"{name}/{slug}"


def _doc_pin_id(name: str, path: str) -> str:
    from . import docs
    if not core.NAME_RE.fullmatch(name):
        raise Refused("invalid instance name")
    try:
        # `path` is inside notes/docs/ already: checked as such, never stripped of a leading "notes/docs/" (a document
        # at notes/docs/notes/docs/x.md is "notes/docs/x.md", and stripping it again named another document)
        return f"{name}/{DOC}{docs._rel(f'{docs.DIR}/{path}')}"
    except docs.Refused as e:
        raise Refused(str(e)) from None


def _doc_there(name: str, path: str) -> bool:
    from . import docs
    try:
        return docs._path(name, path).is_file()
    except (docs.Refused, OSError):             # one unreadable document never takes the sidebar down
        return False


def sidebar(names: list[str]) -> list[dict]:
    """The pinned artifacts and documents of `names` (the instances the sidebar shows) that exist now, the last pinned
    first. An artifact: kind "artifact", instance, slug, title, version and changed. A document: kind "document",
    instance, path (inside notes/docs/), title (the operator's name or its file name), version (sha) and changed.
    A pin is hidden while what it names is missing; deletion by the operator removes it."""
    from . import artifacts, docs, page_seen
    shown = set(names)
    with _lock:
        ids = _read(_pins_path())["ids"]
    out = []
    for pid in ids:
        name, _, rest = pid.partition("/")
        if name not in shown:
            continue
        if rest.startswith(DOC):
            path = rest[len(DOC):]
            try:
                version = docs.digest(name, path)
            except (docs.Refused, OSError):
                version = None
            if version is not None:
                out.append({"kind": "document", "instance": name, "path": path, "title": docs.shown_title(name, path),
                            "version": version, "changed": page_seen.changed(name, "docs", path, version)})
            continue
        try:
            found = artifacts.summary(name, rest)
        except Exception:                       # noqa: BLE001 — one unreadable artifact never empties the sidebar
            found = None
        if found:
            out.append({"kind": "artifact", "instance": name, "slug": rest, "title": found["title"],
                        "version": found["version"], "changed": page_seen.changed(name, "artifacts", rest, found["version"])})
    return out


def artifact_pins(side: list[dict]) -> list[dict]:
    """The pinned artifacts of `sidebar`'s list alone, as apps before document pins read them (`pins` of the API):
    instance, slug, title and version. Dropped once no app in use reads it (`sidebar_pins` replaces it)."""
    return [{k: p[k] for k in ("instance", "slug", "title", "version")} for p in side if p["kind"] == "artifact"]


def pinned(name: str) -> set[str]:
    """The slugs of `name`'s artifacts that are pinned."""
    with _lock:
        ids = _read(_pins_path())["ids"]
    return {pid.partition("/")[2] for pid in ids if pid.partition("/")[0] == name and DOC not in pid}


def pinned_docs(name: str) -> set[str]:
    """The paths (inside notes/docs/) of `name`'s documents that are pinned."""
    with _lock:
        ids = _read(_pins_path())["ids"]
    return {rest[len(DOC):] for pid in ids for n, _, rest in [pid.partition("/")] if n == name and rest.startswith(DOC)}


def set_pin(name: str, slug: str, on: bool) -> dict:
    """Pin an artifact (to the top) or unpin it; either is idempotent. Only an artifact that exists can be pinned. Pins
    of instances that no longer exist are dropped as the list is written."""
    from . import artifacts
    pid = _pin_id(name, slug)
    with _lock:                                 # looked for under the lock: a pin never outlives artifacts.delete
        if on and artifacts.summary(name, slug) is None:
            raise Missing(f"{name} has no artifact {slug}.")
        return _set(pid, on)


def set_doc_pin(name: str, path: str, on: bool) -> dict:
    """Pin a document of notes/docs/ (to the top) or unpin it; either is idempotent. Only a document that exists can be
    pinned; one deleted by the operator is unpinned then and there (forget_doc), one gone otherwise is hidden."""
    pid = _doc_pin_id(name, path)
    with _lock:
        if on and not _doc_there(name, pid.partition("/")[2][len(DOC):]):
            raise Missing(f"notes/docs/{path} is not there (any more).")
        return _set(pid, on)


def forget_doc(name: str, path: str) -> None:
    """A document the operator deleted: its pin goes with it (one made again later starts unpinned)."""
    try:
        pid = _doc_pin_id(name, path)
    except Refused:
        return
    with _lock:
        _set(pid, False)


def _set(pid: str, on: bool) -> dict:
    """Write one pin on or off, under the lock."""
    path = _pins_path()
    data = _read(path)
    names = set(core.instance_names())
    ids = [i for i in data["ids"] if i.partition("/")[0] in names]
    if on and pid not in ids:
        ids.insert(0, pid)                      # pinned again (another device): it keeps its place
    elif not on:
        ids = [i for i in ids if i != pid]
    if ids == data["ids"]:
        return data
    out = {"rev": data["rev"] + 1, "ids": ids}
    _write(path, out)
    return out

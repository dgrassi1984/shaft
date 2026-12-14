"""The operator's favorite documents: a star on a document in notes/docs/, one list per instance for every device (web,
Mac, iPhone, iPad), the last starred first. A star on a document that is gone is not listed and is dropped at the
next write; the operator deleting a document drops its star then and there."""
from pathlib import Path

from . import core, order


class Missing(order.Missing):
    """The document to star is not there (any more)."""


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise order.Refused("invalid instance name")
    return core.SUP_DIR / "web" / "doc-favorites" / f"{name}.json"


def favorites(name: str) -> list[str]:
    """The starred documents' paths (inside notes/docs/), the last starred first, whether or not they exist now."""
    with order._lock:
        return order._read(_path(name))["ids"]


def set_favorite(name: str, rel: str, on: bool) -> bool:
    """Star a document (`on`) or take its star off; either is idempotent. Only a document that exists can be starred;
    stars of documents that no longer exist are dropped as the list is written. Answers whether it is starred now."""
    from . import docs
    rel = docs._rel(rel)                        # docs.Refused for a path outside notes/docs/
    with order._lock:
        here = {d["path"] for d in docs.listing(name)}
        if on and rel not in here:
            raise Missing(f"notes/docs/{rel} is not there (any more).")
        path = _path(name)
        data = order._read(path)
        ids = [i for i in data["ids"] if i in here and i != rel]
        if on:
            ids.insert(0, rel)
        if ids != data["ids"]:
            order._write(path, {"rev": data["rev"] + 1, "ids": ids})
    return on


def forget(name: str, rel: str) -> None:
    """A document the operator deleted: its star goes with it (one made again later starts without one)."""
    with order._lock:
        path = _path(name)
        data = order._read(path)
        if rel in data["ids"]:
            order._write(path, {"rev": data["rev"] + 1, "ids": [i for i in data["ids"] if i != rel]})

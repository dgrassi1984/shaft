"""Private, bounded deck history and pending operator edits."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from datetime import datetime, timezone

from . import core, deck

MAX_VERSIONS = 100
MAX_BYTES = 200_000_000


def _root(name: str):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise deck.Refused("Invalid instance name.")
    return core.SUP_DIR / "web" / "decks" / name


def _path(name, slug):
    return _root(name) / deck.artifacts.slug(slug)


def lock(name, slug):
    return core.config_lock(_path(name, slug))


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _json(path, default):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def _index(path):
    try:
        return [json.loads(line) for line in (path / "index.jsonl").read_bytes().splitlines()]
    except FileNotFoundError:
        return []


def _row(data, files, by):
    return {"version": data["version"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "by": by, "files": {p: hashlib.sha256(raw).hexdigest() for p, raw in files.items()},
            "sizes": {p: len(raw) for p, raw in files.items()}, "problems": data["problems"],
            **{k: data[k] for k in ("title", "order", "skipped")}}


def record(name, slug, data, files, by):
    """Called under the deck lock. Only retention rewrites the append-only index."""
    path = _path(name, slug)
    rows = _index(path)
    if rows and rows[-1]["version"] == data["version"]:
        return
    row = _row(data, files, by)
    previous = rows[-1]["files"] if rows else {}
    row["slides"] = sorted(p[7:-5] for p in previous.keys() | files.keys()
                           if p.startswith("slides/") and previous.get(p) != row["files"].get(p))
    for file, digest in row["files"].items():
        blob = path / "blobs" / digest
        if not blob.exists():
            _write(blob, files[file])
    rows.append(row)
    sizes = {r["files"][p]: size for r in rows for p, size in r["sizes"].items()}
    refs = Counter(sha for r in rows for sha in set(r["files"].values()))
    lines = [json.dumps(r, separators=(",", ":")).encode() + b"\n" for r in rows]
    size = sum(sizes.values()) + sum(map(len, lines))
    first = 0
    while first < len(rows) and (len(rows) - first > MAX_VERSIONS or size > MAX_BYTES):
        size -= len(lines[first])
        for sha in set(rows[first]["files"].values()):
            refs[sha] -= 1
            if refs[sha] == 0:
                size -= sizes[sha]
        first += 1
    index = path / "index.jsonl"
    if first:
        _write(index, b"".join(lines[first:]))
        for blob in (path / "blobs").iterdir():
            if not refs[blob.name]:
                blob.unlink()
    else:
        with index.open("ab") as stream:
            stream.write(lines[-1])


def versions(name, slug):
    with lock(name, slug):
        _observe(name, slug)
        return [{k: row[k] for k in ("version", "at", "by", "slides")}
                for row in reversed(_index(_path(name, slug)))]


def _observe(name, slug):
    try:
        data, files = deck._capture(name, slug)
    except deck.Missing:
        return
    record(name, slug, data, files, name)


def _historical(name, slug, version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{16}", version):
        raise deck.Refused("Invalid deck version.")
    path = _path(name, slug)
    row = next((r for r in reversed(_index(path)) if r["version"] == version), None)
    if row is None:
        raise deck.Missing("That deck version is no longer available.")
    return row, {p: (path / "blobs" / sha).read_bytes() for p, sha in row["files"].items()}


def version(name, slug, version):
    with lock(name, slug):
        row, files = _historical(name, slug, version)
    missing = {f"slides/{sid}.html" for sid in row["order"]} - files.keys()
    inventory = (tuple((p, 0, 0, 0, len(files.get(p, b""))) for p in files.keys() | missing),
                 tuple((p, stat.S_IFREG) for p in files), ())
    data, _ = deck._decode(slug, inventory, lambda p, _: files[p])
    return {**data, "version": row["version"], "problems": row["problems"]}


def restore(name, slug, version, slide=None):
    if slide is not None and (not isinstance(slide, str) or not deck.SLIDE.fullmatch(slide)):
        raise deck.Refused("Invalid slide id.")
    with lock(name, slug):
        _, old = _historical(name, slug, version)
        return deck._restore(name, slug, old, slide)


def record_changes(name, before, now):
    """Observe the changed decks at a reply or cycle boundary, without failing that run."""
    for art in now:
        if art.get("kind") == "deck" and before.get(art["slug"]) != art["version"]:
            try:
                deck.state(name, art["slug"])
            except (deck.Refused, OSError, ValueError) as e:
                core.log(f"{name}: could not record deck {art['slug']}: {e}")


def _notice_root(name):
    folder = _root(name)
    return folder.parent.with_name("deck-notices") / folder.name


def _notice_path(name, slug):
    return _notice_root(name) / (deck.artifacts.slug(slug) + ".json")


def _text(raw):
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _merge(first, last):
    merged = dict(first)
    for key, (old, new) in last.items():
        merged[key] = [merged.get(key, [old])[0], new]
    return {key: pair for key, pair in merged.items() if pair[0] != pair[1]}


def pending(name, slug, before, after, old, new, writing):
    changes = {key: [before[key], after[key]] for key in ("title", "order", "skipped")
               if before[key] != after[key]}
    changes.update({p: [_text(old.get(p)), _text(new.get(p))] for p in writing
                    if p != deck.MANIFEST and old.get(p) != new.get(p) and p.startswith("slides/")})
    other = [p for p in writing if p != deck.MANIFEST and not p.startswith("slides/")]
    changes.update({p: [hashlib.sha256(old[p]).hexdigest() if p in old else None,
                        hashlib.sha256(new[p]).hexdigest() if p in new else None]
                    for p in other if old.get(p) != new.get(p)})
    path = _notice_path(name, slug)
    _write(path, json.dumps(_merge(_json(path, {}), changes)).encode())


def _notice(slug, changes, files):
    folder = f"notes/artifacts/{slug}"
    lines = [f"[The operator edited the deck in {folder}. Keep these changes unless the operator asks otherwise.",
             f"Slide files are at {folder}/slides/<id>.html."]
    labels = {"title": "Title", "order": "Slide order", "skipped": "Skipped slides"}
    budget = 8000
    for key, (old, new) in changes.items():
        if key in labels:
            lines.append(f"{labels[key]}: {json.dumps(old, ensure_ascii=False)} → "
                         f"{json.dumps(new, ensure_ascii=False)}")
            continue
        path = f"{folder}/{key}"
        action = "Added" if old is None else "Deleted" if new is None else "Edited"
        if not key.startswith("slides/"):
            lines.append(f"{action} {path}")
            continue
        differs = _text(files.get(key)) != new
        lines.append(f"{action} {path}" + (" (the current file differs)" if differs else ""))
        if budget:
            diff = "\n".join(difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(),
                                                  f"a/{path}", f"b/{path}", lineterm="", n=2))
            limit = min(2000, budget)
            cut = " … (diff cut)"
            if len(diff) > limit:
                diff = diff[:max(0, limit - len(cut))] + cut[:limit]
            lines.append(diff)
            budget -= len(diff)
    if not budget:
        lines.append("The slide diffs reached 8000 characters. Any remaining diffs were cut.")
    return "\n".join([*lines, "]"])


def take_notices(name):
    """Return rendered notices and the structured changes needed to put them back."""
    notices, taken = [], {}
    for folder in sorted(_notice_root(name).glob("*.json")):
        slug = folder.stem
        try:
            with lock(name, slug):
                changes = _json(folder, {})
                if not changes:
                    continue
                try:
                    _, files = deck._capture(name, slug)
                except (deck.Refused, OSError):
                    files = {}
                notice = _notice(slug, changes, files)
                folder.unlink()
                notices.append(notice)
                taken[slug] = changes
        except (OSError, ValueError, deck.Refused) as e:
            core.log(f"{name}: could not take notices for deck {slug}: {e}")
    return notices, taken


def put_back_notices(name, taken):
    for slug, changes in taken.items():
        with lock(name, slug):
            path = _notice_path(name, slug)
            _write(path, json.dumps(_merge(changes, _json(path, {}))).encode())


def deliver_cycle(name, root):
    """Put the same pending notices in the inbox before a live cycle reads it."""
    taken = {}
    try:
        notices, taken = take_notices(name)
        if notices:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            core.safe_write_bytes(root, f"inbox/{stamp}-from-supervisor-decks.md",
                                  ("From: supervisor\n\n" + "\n\n".join(notices) + "\n").encode(),
                                  exclusive=True)
    except (OSError, deck.Refused, ValueError, core.UnsafePath) as e:
        core.log(f"{name}: could not deliver deck notices for the cycle: {e}")
        put_back_notices(name, taken)

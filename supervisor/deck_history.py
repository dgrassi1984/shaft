"""Private, bounded deck history and pending notices for deck edits, artifact deletions and display names."""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import core, deck, prompt_text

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
        raw = (path / "index.jsonl").read_bytes()
    except FileNotFoundError:
        return []
    lines = raw.splitlines()
    rows = []
    for i, line in enumerate(lines):
        try:
            rows.append(json.loads(line))
        except (ValueError, RecursionError):
            if i != len(lines) - 1 or raw.endswith(b"\n"):
                raise
    return rows


def _index_stamp(path):
    try:
        stamp = (path / "index.jsonl").stat()
        return stamp.st_ino, stamp.st_mtime_ns
    except OSError:
        return None


@contextlib.contextmanager
def writing(name, slug):
    path = _path(name, slug)
    changed = False
    try:
        with lock(name, slug):
            before = _index_stamp(path)
            try:
                yield
            finally:
                changed = _index_stamp(path) != before
    finally:
        if changed:
            try:
                _prune(name)
            except (Exception, SystemExit) as e:
                log_error(f"{name}: could not prune deck history: {e}")


def _prune(name):
    root = _root(name)
    marker = root / ".pruned"
    now = datetime.now(timezone.utc)
    today = now.date().isoformat().encode()
    if marker.is_file() and marker.read_bytes() == today:
        return
    # No deck lock is held here. Take each one before removing its history.
    with core.config_lock(marker):
        if marker.is_file() and marker.read_bytes() == today:
            return
        _write(marker, today)
        cutoff = now - timedelta(days=90)
        for path in root.iterdir():
            if not path.is_dir() or not deck.artifacts.SLUG.fullmatch(path.name):
                continue
            with lock(name, path.name):
                rows = _index(path)
                if not rows or datetime.fromisoformat(rows[-1]["at"]) > cutoff:
                    continue
                try:
                    fd = deck.artifacts._dir_fd(name, path.name)
                except (FileNotFoundError, core.UnsafePath):
                    pass
                else:
                    try:
                        if deck.is_deck(fd):
                            continue
                    finally:
                        os.close(fd)
                shutil.rmtree(path)


def _row(data, files, by):
    return {"version": data["version"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "by": by, "files": {p: hashlib.sha256(raw).hexdigest() for p, raw in files.items()},
            "sizes": {p: len(raw) for p, raw in files.items()}, "problems": data["problems"],
            **{k: data[k] for k in ("title", "order", "skipped")}}


def record(name, slug, data, files, by):
    """Publish the bounded index under the deck lock, then collect unused blobs."""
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
    _write(path / "index.jsonl", b"".join(lines[first:]))
    for blob in (path / "blobs").iterdir():
        if not refs[blob.name]:
            blob.unlink()


def log_error(message):
    with contextlib.suppress(OSError):
        core.log(message)


def record_best_effort(name, slug, data, files, by):
    try:
        record(name, slug, data, files, by)
    except Exception as e:
        log_error(f"{name}: could not record deck {slug}: {e}")


def versions(name, slug):
    with writing(name, slug):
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


def restore(name, slug, version, slide=None, *, live=None):
    if slide is not None and (not isinstance(slide, str) or not deck.SLIDE.fullmatch(slide)):
        raise deck.Refused("Invalid slide id.")
    with writing(name, slug):
        _, old = _historical(name, slug, version)
        return deck._restore(name, slug, old, slide, live)


def record_changes(name, before, now):
    """Observe the changed decks at a reply or cycle boundary, without failing that run."""
    for art in now:
        if art.get("kind") == "deck" and before.get(art["slug"]) != art["version"]:
            try:
                deck.state(name, art["slug"])
            except (deck.Refused, OSError, ValueError) as e:
                core.log(f"{name}: could not record deck {art['slug']}: {e}")


def operator_only(name, slug, before, now):
    if before is None or name == "operator":
        return False
    try:
        with lock(name, slug):
            rows = _index(_path(name, slug))
        if not rows or rows[-1]["version"] != now:
            return False
        # A digest can recur. Keep the card unless the earliest retained matching baseline is safe too.
        start = next((i for i, row in enumerate(rows) if row["version"] == before), None)
        return start is not None and all(row["by"] == "operator" for row in rows[start + 1:])
    except (OSError, ValueError, KeyError, TypeError, RecursionError, deck.Refused) as e:
        log_error(f"{name}: could not attribute deck changes for {slug}: {e}")
    return False


RENAMED = "renamed"                         # a notice's key for a rename: never a slide path or a manifest field


def _notice_root(name):
    folder = _root(name)
    return folder.parent.with_name("deck-notices") / folder.name


def _notice_path(name, slug):
    return _notice_root(name) / (deck.artifacts.slug(slug) + ".json")


def _text(raw):
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _merge(first, last):
    if "deleted" in last:
        return last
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


def deleted(name, slug, title):
    """Replace pending edits with an artifact deletion under the deck lock."""
    _write(_notice_path(name, slug), json.dumps({"deleted": [title, None]}).encode())


def renamed(name, slug, old, new):
    """Note under the deck lock that the operator renamed an artifact; merged with what is pending (the first old
    name, the last new one), dropped by a deletion."""
    path = _notice_path(name, slug)
    pending = _json(path, {})
    if "deleted" in pending:
        return
    _write(path, json.dumps(_merge(pending, {RENAMED: [old, new]})).encode())


def _document_notices(name):
    # A subfolder keeps these out of the artifact slug glob.
    return _notice_root(name) / "documents" / "renames.json"


def document_renamed(name, rel, old, new):
    from . import order
    path = _document_notices(name)
    with core.config_lock(path):
        _write(path, json.dumps(_merge(_json(path, {}), {order.DOC + rel: [old, new]})).encode())


def forget_document(name, rel):
    from . import order
    path = _document_notices(name)
    with core.config_lock(path):
        pending = _json(path, {})
        if pending.pop(order.DOC + rel, None) is not None:
            _write(path, json.dumps(pending).encode())


def _take_document_notices(name):
    from . import docs, order
    path = _document_notices(name)
    with core.config_lock(path):
        changes = _json(path, {})
        notices = []
        for key, (old, new) in changes.items():
            rel = key.removeprefix(order.DOC)
            notices.append(f"[The operator renamed the document {docs.DIR}/{rel}: "
                           f"{prompt_text.one_line(old)} → {prompt_text.one_line(new)}. Every device shows it by that "
                           "name now; its file and path did not change. Call it that when you talk about it.]")
        path.unlink(missing_ok=True)
        return notices, changes


def _renamed_notice(slug, old, new):
    folder = f"notes/artifacts/{slug}/"
    return (f"[The operator renamed the artifact {folder}: {prompt_text.one_line(old)} → {prompt_text.one_line(new)}. "
            "Every device shows it by that name now, whatever title its files carry; call it that.]")


def _deleted_notice(name, slug, title, earlier):
    from . import jobs
    folder = f"notes/artifacts/{slug}/"
    artifact = "the earlier artifact" if earlier else "the artifact"
    message = f"The operator deleted {artifact} {prompt_text.one_line(title)} ({folder})."
    message += " Do not make it again unless they ask."
    try:
        declared, _ = jobs.declared(name)
        publishers = [prompt_text.one_line(job["plugin"]) for job in declared
                      if any(target.startswith(folder) for target in job["publishes"])]
    except (Exception, SystemExit) as e:
        log_error(f"{name}: could not check jobs publishing to {folder}: {e}")
    else:
        if publishers:
            message += (f" Remove targets under {folder} from `publishes` in {', '.join(publishers)}"
                        " or those plugins will keep writing there.")
    return f"[{message}]"


def _notice(slug, changes, files):
    folder = f"notes/artifacts/{slug}"
    lines = [f"[The operator edited the deck in {folder}. Keep these changes unless the operator asks otherwise.",
             f"Slide files are at {folder}/slides/<id>.html."]
    labels = {"title": "Title", "order": "Slide order", "skipped": "Skipped slides"}
    budget = 8000
    for key, (old, new) in changes.items():
        if key in labels:
            lines.append(f"{labels[key]}: {prompt_text.one_line(old)} → "
                         f"{prompt_text.one_line(new)}")
            continue
        path = f"{folder}/{key}"
        action = "Added" if old is None else "Deleted" if new is None else "Edited"
        if not key.startswith("slides/"):
            lines.append(f"{action} {path}")
            continue
        differs = _text(files.get(key)) != new
        lines.append(f"{action} {path}" + (" (the current file differs)" if differs else ""))
        if budget:
            diff = "\n".join(difflib.unified_diff((old or "").split("\n"), (new or "").split("\n"),
                                                  f"a/{path}", f"b/{path}", lineterm="", n=2))
            limit = min(2000, budget)
            cut = " … (diff cut)"
            if len(diff) > limit:
                diff = diff[:max(0, limit - len(cut))] + cut[:limit]
            lines.append(prompt_text.fenced(diff))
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
                edits = {key: pair for key, pair in changes.items() if key not in ("deleted", RENAMED)}
                rendered = []
                if "deleted" in changes:
                    rendered.append(_deleted_notice(name, slug, changes["deleted"][0], bool(edits)))
                elif RENAMED in changes:
                    rendered.append(_renamed_notice(slug, *changes[RENAMED]))
                if edits:
                    try:
                        _, files = deck._capture(name, slug)
                    except (deck.Refused, OSError):
                        files = {}
                    rendered.append(_notice(slug, edits, files))
                folder.unlink()
                notices.extend(rendered)
                taken[slug] = changes
        except (OSError, ValueError, deck.Refused) as e:
            core.log(f"{name}: could not take notices for deck {slug}: {e}")
    try:
        rendered, changes = _take_document_notices(name)
        notices.extend(rendered)
        taken.update(changes)
    except (OSError, ValueError) as e:
        core.log(f"{name}: could not take document rename notices: {e}")
    return notices, taken


def put_back_notices(name, taken):
    from . import docs, order
    documents = {}
    for slug, changes in taken.items():
        if slug.startswith(order.DOC):
            documents[slug] = changes
            continue
        with lock(name, slug):
            if "deleted" not in changes and deck.artifacts.summary(name, slug) is None:
                continue                          # deleted since, and the instance may have heard: its edits are moot
            path = _notice_path(name, slug)
            _write(path, json.dumps(_merge(changes, _json(path, {}))).encode())
    if documents:
        path = _document_notices(name)
        with core.config_lock(path):
            merged = _merge(documents, _json(path, {}))
            live = {}
            for key, pair in merged.items():
                rel = key.removeprefix(order.DOC)
                if order._doc_there(name, rel) and docs.shown_title(name, rel) == pair[1]:
                    live[key] = pair
            _write(path, json.dumps(live).encode())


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

"""What one of my tool calls wrote in notes/docs/ and notes/artifacts/: the supervisor shows a reply's document and
artifact cards from it. Stdlib only.

The supervisor used to show every document or artifact that changed while a reply ran. Replies in other threads run
at the same time, so an answer showed what another thread had just written (2026-12-21). Each call is now looked at
just before and just after it runs, with a stat of each file (no read: a few ms), wherever the call runs: here, in a
plugin or in the supervisor. Calls that only read (READ_ONLY) are not looked at. A writing call of another thread that
runs in the same seconds can still be counted with one of mine: the window is a call, not a reply.
"""
from __future__ import annotations

import os
from pathlib import Path

DOCS, ARTIFACTS = "notes/docs", "notes/artifacts"
# Calls that never write a document or an artifact: not looked at, so a slow one (a search, a page) is never credited
# with what another thread wrote meanwhile.
READ_ONLY = frozenset({"read_file", "list_files", "view_image", "web_search", "fetch_page", "history",
                       "search_memory", "search_corrections"})
NOTHING = {"docs": [], "docs_created": [], "artifacts": [], "artifacts_created": []}


def _walk(base: str, rel: str, out: dict, prefix: str) -> None:
    try:
        entries = os.scandir(base)
    except OSError:
        return
    with entries:
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    _walk(e.path, f"{rel}{e.name}/", out, prefix)
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            out[f"{prefix}{rel}{e.name}"] = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _real_dir(root: Path, rel: str) -> str | None:
    """notes/docs or notes/artifacts below root, never through a symbolic link."""
    path = root
    for part in rel.split("/"):
        path = path / part
        try:
            if path.is_symlink() or not path.is_dir():
                return None
        except OSError:
            return None
    return str(path)


def fingerprint(root: Path) -> dict[str, tuple]:
    """Every file under notes/docs/ ("doc:<path>") and notes/artifacts/ ("art:<slug>/<path>") with its inode, mtime,
    ctime and size. Symbolic links are neither followed nor listed."""
    out: dict[str, tuple] = {}
    for rel, prefix in ((DOCS, "doc:"), (ARTIFACTS, "art:")):
        if (base := _real_dir(Path(root), rel)) is not None:
            _walk(base, "", out, prefix)
    return out


def moved(before: dict[str, tuple], after: dict[str, tuple], origin: dict[str, tuple] | None = None) -> dict:
    """What changed between two fingerprints: {docs, docs_created, artifacts, artifacts_created}, each sorted. A
    document is a .md file; an artifact is its folder's slug. Removed ones are counted as changed. Created: not there
    in `origin` (the reply's first look; `before` when none), so one changed again later in the reply stays created,
    and one removed and written again stays changed."""
    keys = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    origin = before if origin is None else origin
    docs = sorted(k[4:] for k in keys if k.startswith("doc:") and k.endswith(".md"))

    def slug(k: str) -> str:
        return k[4:].split("/", 1)[0]
    arts = {k for k in keys if k.startswith("art:") and "/" in k[4:]}
    slugs = sorted({slug(k) for k in arts})
    had = {slug(k) for k in origin if k.startswith("art:") and "/" in k[4:]}
    return {"docs": docs, "docs_created": sorted(d for d in docs if f"doc:{d}" not in origin and f"doc:{d}" in after),
            "artifacts": slugs, "artifacts_created": sorted(s for s in slugs if s not in had)}


class Watch:
    """One reply's calls: start() before a call, end() after it gives what it moved, or None when it could not be
    seen (the supervisor then shows every change, as before)."""

    def __init__(self, root: Path):
        self.root, self.before, self.origin, self.skipped = Path(root), None, None, False

    def start(self, name: str = "") -> None:
        self.before, self.skipped = None, name in READ_ONLY
        if self.skipped:
            return
        try:
            self.before = fingerprint(self.root)
        except Exception:      # noqa: BLE001 — a folder I broke never stops a reply
            return
        if self.origin is None:
            self.origin = self.before

    def end(self) -> dict | None:
        before, self.before = self.before, None
        if self.skipped:
            return {k: [] for k in NOTHING}
        if before is None:
            return None
        try:
            return moved(before, fingerprint(self.root), self.origin)
        except Exception:      # noqa: BLE001
            return None

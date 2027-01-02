"""Supervisor-side redaction of credential values in text."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

from . import accounts, core, logins, mailbox

SECRET_MIN = 8
# .env names whose values are identities, not credentials: an operator's login addresses or an OAuth client's public
# id. Scrubbing them took the operator's own email address out of 2,833 places in an instance's memory (2026-12-01).
_NOT_CREDENTIAL = re.compile(r"^SHAFT_API_LOGINS$|_CLIENT_ID$")
# Linear patterns only: they run over whole journals (15 MB) after every run. An earlier nested pattern backtracked
# for minutes on one (review of #104).
_NOT_DONE = r"(?!\[redacted|\[secret removed)"
_KEYS = r"(authorization|password|passwd|access_token|refresh_token|client_secret|api[_-]?key|token|secret)"
_FIELD_JSON = re.compile(r'(?i)(")' + _KEYS + r'("[ \t]*:[ \t]*")' + _NOT_DONE + r'((?:\\.|[^"\\\n])+)(")')
# the same field one JSON level down (a tool's JSON arguments quoted inside an episode line): the value ends at \"
_FIELD_JSON_IN = re.compile(r'(?i)(\\")' + _KEYS + r'(\\"[ \t]*:[ \t]*\\")' + _NOT_DONE +
                            r'((?:(?!\\")[^\n])+)(\\")')
_FIELD_KV = re.compile(r'(?i)\b(password|passwd|access_token|refresh_token|client_secret|api[_-]?key)'   # not a bare
                       # token=: code the instance reads is full of token=session
                       r'([ \t]*=[ \t]*)' + _NOT_DONE + r'([^\s"\'&,;\\]{6,})')   # not \: a quoted line break
_BEARER = re.compile(r"(?i)\b(Bearer|Basic)[ \t]+" + _NOT_DONE + r"[A-Za-z0-9._~+/-]{8,}=*")
_KEY_SHAPE = re.compile(r"\b(?:eyJ[\w-]{8,}(?:\.[\w-]*)*|gh[pousr]_\w{8,}|sk-[\w-]{8,})")


def instance_values(root: Path) -> dict[str, str]:
    """Map the instance's credential values to their names, including Google refresh tokens."""
    values = {}
    for name, entry in core.read_secrets(root).items():
        if accounts.is_account(entry):
            if isinstance(value := entry.get("password"), str) and len(value) >= SECRET_MIN:
                values[value] = name
            continue
        if logins.is_login(entry):               # the password in every form it is sent, and the session's tokens
            values.update({v: name for v in logins.secrets_of(entry) if len(v) >= SECRET_MIN})
            continue
        value = entry.get("refresh_token" if core.is_google_key(entry) else "value")
        if isinstance(value, str) and len(value) >= SECRET_MIN:
            values[value] = name
    return values


def secret_values(root: Path | None = None, *, env: dict[str, str] | None = None) -> dict[str, str]:
    """Map configured credential values to names for the supervisor and, when given a root, the instance."""
    values = {value: name for name, value in (core.secrets_env() if env is None else env).items()
              if len(value) >= SECRET_MIN and not _NOT_CREDENTIAL.search(name)}
    try:
        if key := mailbox.read_key(core.SUP_DIR / "web" / mailbox.FILENAME):
            values[key["key"]] = "SHAFT_MAILBOX_KEY"
    except (OSError, ValueError):
        pass
    if root is not None:
        values.update(instance_values(root))
    return values


def scrub(text: str, values: dict[str, str], *, replacement: str | None = None) -> tuple[str, int]:
    """Replace known values and credential fields. Return the new text and the number of replacements."""
    markers = {}
    for value, name in values.items():
        if len(value) >= SECRET_MIN:
            label = re.sub(r"[^\w-]", "_", name)
            marker = replacement or ("[redacted]" if any(v in label for v in values) else f"[redacted:{label}]")
            for form in {value, json.dumps(value, ensure_ascii=False)[1:-1], json.dumps(value)[1:-1]}:
                markers[form] = marker
                if form != value:
                    markers[json.dumps(form, ensure_ascii=False)[1:-1]] = marker
    count = 0
    if markers:
        pattern = "|".join(re.escape(value) for value in sorted(markers, key=len, reverse=True))
        text, count = re.subn(pattern, lambda match: markers[match[0]], text)

    generic = replacement or "[redacted]"
    for pattern in (_FIELD_JSON, _FIELD_JSON_IN):
        text, n = pattern.subn(lambda m: f"{m[1]}{m[2]}{m[3]}{generic}{m[5]}", text)
        count += n
    text, n = _FIELD_KV.subn(lambda m: f"{m[1]}{m[2]}{generic}", text)
    count += n
    text, n = _BEARER.subn(lambda m: f"{m[1]} {generic}", text)
    count += n
    if replacement is not None:  # Claude notes also have the original key-shape filters
        text, n = _KEY_SHAPE.subn(generic, text)
        count += n
    return text, count


JOURNAL = "memory/journal.md"
OVERLAP = 256   # bytes before a mark scanned again: a value cut by the mark is still found


def marks(root: Path) -> dict[str, int]:
    """Sizes of the append-only mind files before a run, so scrub_mind reads only what the run added (a whole journal
    is 15 MB: scanning it after every run took seconds)."""
    out = {}
    for rel in (JOURNAL, f"memory/episodes/{date.today().isoformat()}.jsonl"):
        stamp = core.file_stamp(root, rel)
        if stamp is not None:
            out[rel] = stamp[4]   # (dev, inode, mtime, ctime, size)
    return out


def scrub_mind(name: str, root: Path, since: datetime, marks: dict[str, int] | None = None,
               seen: dict | None = None) -> int:
    """Scrub what a run wrote to the journal, its dated episodes and its messages: known secret values (the
    supervisor's and the instance's) and credential fields. `marks` (from marks(), taken before the run) limits an
    append-only file to the part the run added. `seen`: a second call with the same dict reads again only the files
    changed since the first."""
    from .gate import _write_fresh

    values, marks = secret_values(root), marks or {}
    episodes, messages = "memory/episodes", "memory/messages"
    paths = [JOURNAL]
    for entry in core.list_beneath(root, episodes):
        if not entry.endswith(".jsonl"):
            continue
        try:
            day = date.fromisoformat(entry.removesuffix(".jsonl"))
        except ValueError:
            continue
        if since.date() <= day <= date.today():
            paths.append(f"{episodes}/{entry}")
    since_ns = since.timestamp() * 1e9
    for entry in core.list_beneath(root, "memory"):   # a rewritten journal's copy (runner: journal.rejected-*.md)
        if entry.startswith("journal.rejected-") and entry.endswith(".md"):
            stamp = core.file_stamp(root, f"memory/{entry}")
            if stamp is not None and max(stamp[2:4]) >= since_ns:
                paths.append(f"memory/{entry}")
    for entry in core.list_beneath(root, messages):
        rel = f"{messages}/{entry}"
        stamp = core.file_stamp(root, rel)
        if stamp is not None and max(stamp[2:4]) >= since_ns:  # mtime or ctime (moving an inbox message preserves mtime)
            paths.append(rel)

    count = 0
    for rel in paths:
        if seen is not None:
            stamp = core.file_stamp(root, rel)
            if stamp is not None and seen.get(rel) == stamp:
                continue
        try:
            data = core.read_beneath(root, Path(rel).parts)
        except (FileNotFoundError, core.UnsafePath):
            continue
        start = max(0, marks[rel] - OVERLAP) if rel in marks and marks[rel] <= len(data) else 0
        clean, n = scrub(data[start:].decode("utf-8", errors="surrogateescape"), values)
        if n:   # read again under the mind's write lock: a run beside this one may have appended meanwhile (#419)
            with core.mind_writes(root):
                data = core.read_beneath(root, Path(rel).parts)
                clean, n = scrub(data[start:].decode("utf-8", errors="surrogateescape"), values)
                _write_fresh(root, rel, data[:start] + clean.encode("utf-8", errors="surrogateescape"))
            count += n
        if seen is not None:
            seen[rel] = stamp                    # once it was read and is clean: a failed look is taken again
    if count:
        core.log(f"{name}: redacted {count} secret value(s) in its mind files")
    return count

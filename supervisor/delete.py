"""Remove an instance and every trace of it (`shaft delete <name>`).

Refused while anything runs for it (`shaft kill <name>` first). Then, holding its run lock so no reply or wake can
start: an archive in .supervisor/deleted/<name>-<stamp>.tar.gz (unless --no-archive) — its mind store, a git bundle of
its branch, its folder without what can be rebuilt (.venv, .uv, .tmp), every file of its under .supervisor/ but its
provenance and episode indexes (rebuilt from the episodes, which the archive holds) and its SSH keys, and every
row purged from the shared records — then the removal: the files named by it, its entries and rows in the shared
files, its Telegram token, its worktree and branch, its mind store last. Each step can run again: a delete interrupted
half-way is finished by running it again, and it also clears the leftovers of an instance whose folder is gone.

Every place an instance's state lives is listed here (`own_files`, `shared_edits`); what reads them by a name copes
with a name that is no longer an instance (trial.py, metrics.py, jobs.py, api.py, telegram.py) and never writes into
instances/<name>/ for it — that would recreate a half folder that blocks `shaft new <name>`.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from itertools import count
from pathlib import Path
from typing import Callable

from . import logs, order
from .core import INSTANCES, NAME_RE, PROJECT, SUP_DIR, git, jsonl_lines, log, set_paused

ARCHIVES = "deleted"
SKIP_IN_FOLDER = {".venv", ".uv", ".tmp", "__pycache__"}   # rebuilt on demand (pyenv.py) or scratch


class Refused(Exception):
    pass


# -- what belongs to it ----------------------------------------------------------------------------------------------
def _matching(folder: Path, pattern: str) -> list[Path]:
    """Entries of `folder` whose whole name matches `pattern` (a regex: `wisp-*` must not take `wisp-2`'s files)."""
    rx = re.compile(pattern)
    return sorted(p for p in folder.iterdir() if rx.fullmatch(p.name)) if folder.is_dir() else []


def own_files(name: str) -> list[Path]:
    """Every file or folder that is the instance's alone, under .supervisor/ (and its battery items' backup)."""
    from . import allowances, battery
    n, s = re.escape(name), SUP_DIR
    ts = r"\d{8}-\d{6}"
    exact = [s / f"{name}.sb", *s.glob(f"{name}-reply-*.sb"), s / f"core-changed-{name}", s / f"manual-wake-{name}.log", s / f"talk-history-{name}",
             s / f"update-{name}.log", s / f"update-queued-{name}", s / f"update-held-{name}",
             s / f"update-retry-{name}.json", s / f"backfill-value-{name}.log",
             s / "locks" / f"recap-{name}.lock", s / "conversations" / name, s / "replying" / name, s / "preparing" / name,
             s / "judgments" / f"{name}.jsonl", s / "judgments" / f"{name}-second.jsonl",
             s / "judgments" / f"{name}-unsampled.jsonl", s / "judgments" / f"{name}-surprise-baseline.jsonl",
             s / "judgments" / f"{name}-surprise-baseline-cross-judge.jsonl", s / "judgments" / f"{name}-surprise-control.jsonl",
             s / "judgments" / f"{name}-traits.json", s / "use_regrade" / f"{name}.jsonl",
             s / "matured" / f"{name}.jsonl", s / "matured" / f"{name}.day", s / "code_changes" / f"{name}.jsonl",
             s / "gate-held" / name, s / "gate-runs" / f"{name}.jsonl",
             s / "probation" / f"{name}.json", s / "ssh" / f"{name}.jsonl", s / "ssh-keys" / name,
             s / "mac-commands" / f"{name}.jsonl",
             s / "egress" / f"{name}.jsonl", s / "egress" / f"{name}-offline.jsonl",
             s / "egress" / f"{name}-control-offline.jsonl", s / "trials" / f"egress-{name}.jsonl", s / "trials" / name,
             s / "jobs" / f"{name}.jsonl", s / "watch" / name, s / "battery" / f"off-{name}", s / "battery" / "results" / f"{name}.jsonl",
             s / "battery" / f"{name}.sb", s / "battery" / f"{name}-control.sb", s / "battery" / "control" / name,
             s / "battery" / "exam" / name, s / "web" / "comments" / f"{name}.json", s / "web" / "decks" / name,
             s / "web" / "group-context" / f"{name}.json", s / "web" / "group-context" / f"{name}.lock",
             s / "web" / "thread-groups" / f"{name}.json",
             s / "web" / "work-groups" / f"{name}.json", s / "web" / "work-groups" / f"{name}.lock",
             s / "web" / "thread-pins" / f"{name}.json",
             s / "web" / "doc-autosaves" / f"{name}.json",
             s / "web" / "doc-favorites" / f"{name}.json",
             s / "web" / "page-seen" / f"{name}.json",
             s / "actions" / f"{name}.jsonl", *(s / "drafts" / f"{name}{suffix}" for suffix in (".json", ".lock", ".cards.lock")),
             *allowances.files(name),
             s / "mail-drafts" / f"{name}.json", s / "mail-drafts" / f"{name}.lock",
             *(s / "work" / f"{name}{suffix}" for suffix in (".json", ".lock", ".file.lock", ".draft.lock")),
             s / "waits" / f"{name}.json", s / "waits" / f"{name}.lock",
             s / "web" / "thread-order" / f"{name}.json",
             s / "web" / "deck-notices" / name, s / "web" / "doc-history" / name, s / "generations" / name, s / "tools" / f"{name}.json",
             s / "instance-notices" / f"{name}.json",
             s / "baselines" / f"{name}.json", s / "baselines" / f"{name}.files",
             s / "judgments" / f"{name}-anchoring.jsonl", s / "expectations" / f"{name}.jsonl",
             s / "expectations" / f"{name}-operator-said.jsonl",
             s / "expectations" / f"{name}-scored.jsonl", s / "expectations" / f"{name}-baselines.jsonl",
             s / "experiments" / f"{name}.jsonl",
             s / "experiments" / f"{name}-workspace.jsonl",
             # left by the gauges and the claim lint (removed in #10): an instance from before still has them
             s / "gauges" / f"{name}.jsonl", s / "claimlint" / f"{name}.jsonl", s / "claimlint" / f"{name}.lock",
             s / "probation" / f"{name}.jsonl", s / "verdicts" / f"{name}.json", s / "idle_exits" / f"{name}.jsonl",
             s / "unrecorded_orders" / f"{name}.jsonl",
             # a new instance of the same name must not start under this one's orders, corrections and urgent alerts
             *(s / "orders" / f"{name}{suffix}.jsonl" for suffix in ("", "-checks")),
             s / "orders" / "corrections" / f"{name}.jsonl",
             *(s / "urgent-alerts" / f"{name}{suffix}.jsonl" for suffix in ("", "-notes")),
             s / "unrecorded_orders" / f"{name}.lock", s / "wake_reasons" / f"{name}.json",
             s / "wake_reasons" / f"{name}.tmp",
             s / "memory-exam" / name, s / "episode-index" / name, s / "ledger_mirror" / name, s / "served" / f"{name}.jsonl", s / "served" / f"{name}.runs.jsonl",
             *(s / "provenance" / f"{name}.sqlite{suffix}" for suffix in ("", "-journal", "-wal", "-shm"))]
    found = [p for p in exact if p.exists() or p.is_symlink()]
    found += _matching(s / "judgments" / "second-cases", rf"{n}@.+")
    found += _matching(s / "gate-logs", rf"{n}-{ts}-\d+\.log")
    found += _matching(s / "rejected", rf"{n}-{ts}-\d+")
    found += _matching(s / "battery", rf"control-{n}(-.*)?\.log")
    found += _matching(s / "evals", rf"(battery-{n}(-control)?|distinct-{n})-{ts}\.json")
    found += _matching(s / "datasets", rf"{n}-{ts}") + _matching(s / "adapters", rf"{n}-{ts}")
    found += _matching(s / "operator-inbox", rf"\d{{8}}-\d{{6}}-\d+-from-{n}\.md")
    found += _matching(s / "operator-inbox" / "read", rf"\d{{8}}-\d{{6}}-\d+-from-{n}\.md")
    found += _matching(s / "operator-inbox" / "attachments", rf"\d{{8}}-\d{{6}}-\d+-from-{n}")
    for folder in sorted((s / "battery" / "items").glob("*")) + sorted(Path(battery.BACKUP).glob("*")):
        found += [p for p in [folder / f"recall-{name}.json"] if p.exists()]
    found += [p for p in sorted((s / "evals").glob("breed-*.json")) if _bred_with(p, name)]
    for kind in ("chats", "cards"):
        found += [p for p in sorted((s / "web" / kind).glob("*.json")) if _field(p, "instance") == name]
    return found


def _bred_with(path: Path, name: str) -> bool:
    """A breed record names its parents and child in its file name, but names may hold '-': read who it was."""
    try:
        rec = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    return name in {rec.get("a"), rec.get("b"), rec.get("child")} or name in (rec.get("parents") or [])


def _field(path: Path, key: str):
    try:
        return json.loads(path.read_text()).get(key)
    except (OSError, ValueError, AttributeError):
        return None


# -- its rows and entries in the shared files ------------------------------------------------------------------------
@dataclass
class Edit:
    """One shared file and how to take the instance out of it: purge(text) -> (new text, what was taken out)."""
    path: Path
    purge: Callable[[str], tuple[str, list]]
    lock: Callable | None = None   # a context manager the file's own writers hold, if they hold one


def _jsonl(pred) -> Callable[[str], tuple[str, list]]:
    def purge(text: str) -> tuple[str, list]:
        keep, out = [], []
        for line in jsonl_lines(text, keepends=True):
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            (out if isinstance(row, dict) and pred(row) else keep).append(line)
        return "".join(keep), out
    return purge


def _log_lines(name: str) -> Callable[[str], tuple[str, list]]:
    """A text log's lines about the instance: those whose subject — the word after the timestamp — is it
    ('[2026-10-20 14:18:52] wisp: start live', '… wisp http_request …', '… wisp@trial:…'). A line that only mentions
    it in passing is another subject's."""
    rx = re.compile(rf"^\[[^\]]*\] {re.escape(name)}(:|@|\s|$)")

    def purge(text: str) -> tuple[str, list]:
        keep, out = [], []
        for line in text.splitlines(keepends=True):
            (out if rx.match(line) else keep).append(line)
        return "".join(keep), out
    return purge


def _json(fn) -> Callable[[str], tuple[str, list]]:
    """fn(data) takes the instance out of the loaded JSON in place and returns what it took (falsy: nothing)."""
    def purge(text: str) -> tuple[str, list]:
        try:
            data = json.loads(text)
        except ValueError:
            return text, []
        taken = fn(data)
        return (json.dumps(data, indent=1, ensure_ascii=False), [taken]) if taken else (text, [])
    return purge


def _pop(*path: str):
    """Take data[path[0]]…[path[-1]] out (a missing level: nothing)."""
    def fn(data):
        for key in path[:-1]:
            data = data.get(key) if isinstance(data, dict) else None
        return {path[-1]: data.pop(path[-1])} if isinstance(data, dict) and path[-1] in data else None
    return fn


def _all(*fns):
    def fn(data):
        taken = [t for f in fns if (t := f(data))]
        return taken or None
    return fn


def _telegram_edits(name: str) -> list[Edit]:
    from . import telegram

    def telegram_state(data):
        taken = _all(_pop("bots", name), _pop("offsets", name), _pop("pending", name), _pop("requests", name), _pop("failures", name),
                     _pop("quarantined", name))(data) or []
        if isinstance(data, dict):
            for key in ("questions", "replies"):
                refs = data.get(key) or {}
                gone = {k: refs.pop(k) for k in [k for k in refs if k.partition(":")[0] == name]}
                if gone:
                    taken.append({key: gone})
        return taken or None

    return [Edit(SUP_DIR / file, _json(telegram_state), telegram.editing_lock)
            for file in (telegram.BACKUP, telegram.STATE)]


def shared_edits(name: str) -> list[Edit]:
    from . import autonomy, battery, consult, display_names, jobs, reminders
    s = SUP_DIR
    mine = lambda v: v == name or (isinstance(v, str) and v.startswith(name + "@"))   # 'wisp@trial:t-…:0A' too

    def jobs_state(data):
        taken = _all(_pop("jobs", name), _pop("wake", name))(data) or []
        if name in (data.get("reported") or []):
            data["reported"] = [n for n in data["reported"] if n != name]
            taken.append({"reported": name})
        return taken or None

    def dismissed(data):
        if not isinstance(data, list):
            return None
        gone = [i for i in data if f":{name}:" in i or i.endswith(f":{name}")]
        for i in gone:
            data.remove(i)
        return gone or None

    def answered(data):                                  # the API's kept answers (api.Answered), keyed "<name>:<id>"
        if not isinstance(data, dict):
            return None
        gone = {k: data.pop(k) for k in [k for k in data if k.split(":")[0] == name]}
        return [gone] if gone else None

    def pins(data):                  # its artifacts and documents pinned to the sidebar (order.sidebar): a new instance of that name starts with none
        if not isinstance(data, dict) or not isinstance(data.get("ids"), list):
            return None
        gone = [i for i in data["ids"] if isinstance(i, str) and i.partition("/")[0] == name]
        if gone:
            data["ids"] = [i for i in data["ids"] if i not in gone]
            data["rev"] = int(data.get("rev") or 0) + 1
        return gone

    def artifact_names(data):
        names = data.get("names") if isinstance(data, dict) else None
        if not isinstance(names, dict):
            return None
        gone = {k: names.pop(k) for k in [k for k in names if k.partition("/")[0] == name]}
        return {"names": gone} if gone else None

    def reminder_rows(data):
        rows = data.get("reminders") if isinstance(data, dict) else None
        if not isinstance(rows, dict):
            return None
        gone = [r for r in rows.values() if isinstance(r, dict) and r.get("instance") == name]
        for r in gone:
            del rows[r["id"]]
        return gone

    def dismissed_consults(data):
        gone = [r for r in data if mine(r.get("instance"))]
        data[:] = [r for r in data if not mine(r.get("instance"))]
        return gone

    edits = [Edit(s / "jobs" / "state.json", _json(jobs_state), jobs._editing_lock),
             Edit(s / "api-answered.json", _json(answered)),
             Edit(s / "schedule.json", _json(_all(_pop("wakes", name), _pop("cycles", name), _pop("skipped", name),
                                                   _pop("idle_exits", name), _pop("message_wakes", name),
                                                   _pop("plan_waits", name))),
                  autonomy.editing_lock),
             Edit(s / "battery" / "schedule.json", _json(_pop(name)), battery.schedule_lock),
             Edit(s / "recaps.json", _json(_pop(name))),
             Edit(s / "evals" / "surprise-baseline.json", _json(_pop("instances", name))),
             *_telegram_edits(name),
             Edit(s / "top_dismissed.json", _json(dismissed)),
             Edit(s / "web" / "artifact-pins.json", _json(pins), lambda: order._lock),
             Edit(s / "web" / "artifact-names.json", _json(artifact_names), lambda: display_names._names_lock),
             # its reminders (reminders.py): a later instance of the same name never gets the deleted one's
             Edit(s / "reminders" / "reminders.json", _json(reminder_rows), reminders.store_lock),
             Edit(s / "cloud_usage.jsonl", _jsonl(lambda r: mine(r.get("instance")))),
             Edit(s / "consult_usage.jsonl", _jsonl(lambda r: mine(r.get("instance"))), consult.editing_lock),
             Edit(s / "consult_reservations.json", _json(dismissed_consults), consult.editing_lock),
             Edit(s / "coder_usage.jsonl", _jsonl(lambda r: mine(r.get("instance")))),
             Edit(s / "trial_usage.jsonl", _jsonl(lambda r: mine(r.get("instance")))),
             Edit(s / "doorbell.jsonl", _jsonl(lambda r: mine(r.get("instance")))),
             Edit(s / "judge_usage.jsonl", _jsonl(lambda r: str(r.get("purpose", "")).split()[-1:] == [name])),
             Edit(s / "messages.jsonl", _jsonl(lambda r: name in (r.get("from"), r.get("to"))))]
    broker_log = s / "broker.log"
    purge_log = _log_lines(name)
    edits.append(Edit(broker_log, purge_log, lambda: logs.append_lock(broker_log)))
    edits.extend(Edit(path, purge_log) for path in logs.archives(broker_log))
    for log_file in ("supervisor.log", "trials/broker.log", "battery/broker.log", "top-actions.log", "web-actions.log"):
        edits.append(Edit(s / log_file, purge_log))
    return [e for e in edits if e.path.exists()]


def _rewrite(edit: Edit, apply: bool) -> list:
    """What `edit` takes out of its file now; with `apply`, the file without it. A writer that appends meanwhile
    (the ledgers are appended by other processes, without a lock) makes it read and filter again: nothing appended
    is lost."""
    compressed = edit.path.suffix == ".gz"
    raw_log = compressed or edit.path == SUP_DIR / "broker.log"
    for _ in range(20):
        try:
            before = edit.path.stat()
            if compressed:
                text = gzip.decompress(edit.path.read_bytes()).decode("utf-8", errors="surrogateescape")
            elif raw_log:
                text = edit.path.read_bytes().decode("utf-8", errors="surrogateescape")
            else:
                text = edit.path.read_text()
        except FileNotFoundError:
            return []
        new, taken = edit.purge(text)
        if not apply or not taken:
            return taken
        if compressed:
            logs.replace_archive(edit.path, new.encode("utf-8", errors="surrogateescape"), before.st_mode & 0o777)
            return taken
        tmp = edit.path.with_name(f".{edit.path.name}.delete-{os.getpid()}")
        tmp.write_text(new, errors="surrogateescape" if raw_log else None)
        os.chmod(tmp, before.st_mode & 0o777)
        now = edit.path.stat()
        if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):
            os.replace(tmp, edit.path)
            return taken
        tmp.unlink(missing_ok=True)
        time.sleep(0.05)
    raise RuntimeError(f"{edit.path} kept changing while the deleted instance's rows were taken out; run it again")


def _edit(edit: Edit, apply: bool) -> list:
    if edit.lock is None:
        return _rewrite(edit, apply)
    with edit.lock():
        return _rewrite(edit, apply)


# -- its Telegram token, in the supervisor's .env (never read out, never archived) ----------------------------------------
def _env_key(name: str) -> str:
    from .telegram import token_key
    return token_key(name)


def _env_has(key: str) -> bool:
    path = PROJECT / ".env"
    return path.exists() and any(l.startswith(f"{key}=") for l in path.read_text().splitlines())


def _env_drop(key: str) -> bool:
    path = PROJECT / ".env"
    if not path.exists():
        return False
    lines = path.read_text().splitlines()
    keep = [l for l in lines if not l.startswith(f"{key}=")]
    if len(keep) == len(lines):
        return False
    tmp = path.with_name(f".env.delete-{os.getpid()}")
    tmp.write_text("\n".join(keep) + ("\n" if keep else ""))
    tmp.chmod(0o600)
    os.replace(tmp, path)
    return True


# -- the whole of it -------------------------------------------------------------------------------------------------
@dataclass
class Found:
    name: str
    folder: Path | None
    branch: bool
    mind: Path | None
    files: list[Path] = field(default_factory=list)
    edits: list[tuple[Edit, list]] = field(default_factory=list)
    token: bool = False
    archived: int = 0             # its documents in the archive, which stay (supervisor/archive.py)

    def anything(self) -> bool:
        return bool(self.folder or self.branch or self.mind or self.files or self.edits or self.token)

    def describe(self) -> list[str]:
        out = []
        if self.folder:
            out.append(f"its folder {_shown(self.folder)}")
        if self.branch:
            out.append(f"branch instance/{self.name}")
        if self.mind:
            out.append(f"its mind store {_shown(self.mind)}")
        if self.files:
            out.append(f"{len(self.files)} file(s) of its under .supervisor/")
        if self.edits:
            rows = sum(len(t) for _, t in self.edits)
            out.append(f"{rows} row(s)/entr(y/ies) in {len(self.edits)} shared file(s)")
        if self.token:
            out.append("its Telegram bot token")
        if self.archived:
            out.append(f"not its {self.archived} document(s) in the archive, which stay there")
        return out


def find(name: str) -> Found:
    with logs.maintenance(SUP_DIR / "broker.log") if SUP_DIR.is_dir() else nullcontext():
        return _find(name)


def _archived(name: str) -> int:
    from . import archive as documents
    try:
        return documents.count(name)
    except documents.Refused:              # settle() refuses the delete and says why
        return 0


def _find(name: str) -> Found:
    from . import mind
    folder = INSTANCES / name
    branch = bool(git("rev-parse", "--verify", "-q", f"refs/heads/instance/{name}", check=False).stdout.strip())
    store = mind.store(name)
    edits = [(e, taken) for e in shared_edits(name) if (taken := _edit(e, apply=False))]
    return Found(name, folder if folder.exists() or folder.is_symlink() else None, branch,
                 store if store.exists() else None, own_files(name), edits, _env_has(_env_key(name)), _archived(name))


def archive(f: Found, stamp: str) -> Path:
    """One tar.gz with everything of it that delete removes (but its bot token); read back whole before it counts."""
    out_dir = SUP_DIR / ARCHIVES
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".archive-") as tmp:
        for attempt in count(1):
            suffix = "" if attempt == 1 else f"-{attempt}"
            final = out_dir / f"{f.name}-{stamp}{suffix}.tar.gz"
            if os.path.lexists(final):
                continue
            part = Path(tmp) / final.name
            _write_archive(f, stamp, part)
            try:
                os.link(part, final)   # publish the verified archive without replacing an existing file
            except FileExistsError:
                part.unlink()
                continue
            return final


def _write_archive(f: Found, stamp: str, part: Path) -> None:
    skip_folder = lambda ti: None if Path(ti.name).name in SKIP_IN_FOLDER or ti.name == "folder/.git" else ti
    with tempfile.TemporaryDirectory(prefix="shaft-delete-") as tmp, tarfile.open(part, "w:gz") as tar:
        if f.mind:
            tar.add(f.mind, arcname="mind.git")
        if f.branch:
            bundle = Path(tmp) / f"instance-{f.name}.bundle"
            git("bundle", "create", "-q", str(bundle), f"refs/heads/instance/{f.name}")
            tar.add(bundle, arcname=bundle.name)
        if f.folder:
            tar.add(f.folder, arcname="folder", filter=skip_folder)
        for p in f.files:
            if any(p.is_relative_to(SUP_DIR / folder) for folder in ("provenance", "episode-index")):
                continue   # removed, not archived: rebuilt from the archived episodes (100+ MB on a long record)
            if p.is_relative_to(SUP_DIR / "ssh-keys"):
                continue   # a private key is never kept: a restored instance's hosts are added again
            arc = (f"supervisor/{p.relative_to(SUP_DIR)}" if p.is_relative_to(SUP_DIR)
                   else f"elsewhere/{p.name}" if not p.is_dir() else f"elsewhere/{p.parent.name}/{p.name}")
            tar.add(p, arcname=arc)
        for edit, taken in f.edits:
            body = "".join(t if isinstance(t, str) else json.dumps(t, ensure_ascii=False) + "\n" for t in taken)
            relative = edit.path.relative_to(SUP_DIR)
            if relative.suffix == ".gz":
                relative = relative.with_suffix("")   # the purged rows are plain text inside the tar
            _add_bytes(tar, f"purged/{relative}", body.encode(errors="surrogateescape"))
        _add_bytes(tar, "RESTORE.md", RESTORE.format(name=f.name, stamp=stamp, archive=part.name).encode())
    with tarfile.open(part, "r:gz") as tar:   # every member decompressed once: a truncated archive fails here
        for member in tar:
            if member.isfile():
                tar.extractfile(member).read()


def _add_bytes(tar: tarfile.TarFile, arcname: str, data: bytes) -> None:
    info = tarfile.TarInfo(arcname)
    info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
    tar.addfile(info, io.BytesIO(data))


RESTORE = """# {name}, deleted {stamp}

What `shaft delete {name}` removed, kept here. To bring it back by hand (no `shaft new {name}` meanwhile):

    mkdir /tmp/{name} && tar -xzf .supervisor/deleted/{archive} -C /tmp/{name}
    git fetch /tmp/{name}/instance-{name}.bundle refs/heads/instance/{name}:refs/heads/instance/{name}
    git worktree add instances/{name} instance/{name}
    rsync -a /tmp/{name}/folder/ instances/{name}/          # its mind, notes, browser profile, own secrets
    mv /tmp/{name}/mind.git .supervisor/minds/{name}.git
    rsync -a /tmp/{name}/supervisor/ .supervisor/          # its records (tools, judgments, trials, …)

purged/ holds its rows taken out of the shared files (ledgers, logs, state): append them back if you need them.
Its Telegram bot token is not here: `shaft telegram token {name}` sets one again.
"""


def delete(name: str, *, keep_archive: bool = True, unsaved: str = "", say=print) -> int:
    """Remove the instance (refusals raise Refused). The caller has asked for the confirmation. `unsaved`: the token of
    the list of documents missing from the document archive that the operator agreed to lose (documents.unsaved)."""
    from . import archive as documents, browser, core, doc_search, docs, kill, mac_commands, mind, pinned_cards, telegram, work
    from .runner import Busy, end_warm, run_lock
    if not NAME_RE.match(name) or name == "operator":
        raise Refused(f"not an instance name: {name!r}")
    found = find(name)
    if not found.anything():
        raise Refused(f"no instance named {name!r}, and nothing of one left")
    try:   # a quiet voice session's process holds nothing, but its folder goes: ended first, never in the way
        with run_lock(name, wait=False, kind="delete"):
            end_warm(name)
    except Busy:
        pass   # a reply holds it: kill.running says so
    if left := kill.running(name):
        raise Refused(f"{name} is busy ({'; '.join(left)}): shaft kill {name} first")
    unsearched = None
    try:
        broker_log = SUP_DIR / "broker.log"
        with run_lock(name, wait=False, kind="delete"), docs.going(name), logs.maintenance(broker_log):
            logs.discard_staging(broker_log)
            try:                  # its last changes, before anything of it is listed or goes
                documents.settle(name, unsaved)
            except documents.Refused as e:
                raise Refused(f"{name} was not deleted: {e}") from None
            found = _find(name)   # keep rotation out between collecting rows for the backup and purging them
            if not found.anything():
                raise Refused(f"no instance named {name!r}, it was just deleted")
            was_paused = core.paused_alone(name)
            set_paused(name, True, reason="a delete")
            own_accounts = bool(found.folder and (found.folder / "secrets").exists())
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                where = archive(found, stamp) if keep_archive else None
                documents.retire(name, unsaved)   # nothing of it has gone yet; from here the archive no longer follows it
            except BaseException as e:
                if not was_paused:
                    set_paused(name, False, reason="a delete that did not go through")
                if isinstance(e, documents.Refused):
                    raise Refused(f"{name} was not deleted: {e}") from None
                raise
            log(f"delete {name} by operator: " + ", ".join(found.describe())
                + (f"; archived to {_shown(where)}" if where else "; no archive (--no-archive)"))
            mac_commands.forget(name)
            if found.folder:
                browser.sweep(found.folder)   # no orphaned Chromium keeps its profile open
            telegram_edits = _telegram_edits(name)
            telegram_paths = {e.path for e in telegram_edits}
            for edit, _ in found.edits:
                if edit.path not in telegram_paths:
                    _edit(edit, apply=True)
            if any(path.exists() for path in telegram_paths):
                # Recheck both under one lock: a new save may have populated the backup since find().
                with telegram.editing_lock():
                    for edit in telegram_edits:
                        _edit(edit, apply=True)
            if found.token:
                _env_drop(_env_key(name))
            for p in found.files:
                if p.parent == SUP_DIR / "work":
                    continue  # The filing process may still be returning from a model call.
                if p.parent == SUP_DIR / "generations":
                    continue  # Last: stopped before its folder went and resumed, it is still the archive's instance.
                if p.parent == SUP_DIR / "web" / "cards":
                    with pinned_cards.store_lock(p.parent):
                        _remove(p)
                else:
                    _remove(p)
            _remove_git(name, found)
            mac_commands.forget(name)     # again: until its folder went, a Mac could still name it
            try:
                doc_search.forget()
            except OSError as e:
                unsearched = e
            work.forget(name)
            if found.mind:
                shutil.rmtree(found.mind)
            documents.forget_generation(name)
    except docs.Refused as e:
        raise Refused(f"{name} was not deleted: {e}") from None
    except Busy:
        raise Refused(f"{name} was just taken by a run: shaft kill {name} first") from None
    (SUP_DIR / "locks" / f"{name}.lock").unlink(missing_ok=True)
    set_paused(name, False, reason="a delete")
    gone = [p for p in own_files(name) if p.exists()] + ([INSTANCES / name] if (INSTANCES / name).exists() else [])
    if gone or mind.exists(name):
        raise RuntimeError(f"{name}: still there after the delete: {', '.join(map(str, gone or [mind.store(name)]))}")
    say(f"deleted {name}: " + ", ".join(found.describe()))
    if own_accounts:
        say(f"note: accounts {name} signed in to on its own (its secrets/) are not revoked: revoke them at the "
            "provider if they should end too")
    # The app API receives only the last line from actions.run_now.
    say(f"archive: {_shown(where)} (RESTORE.md inside)" if where else "no archive kept")
    if unsearched:
        say(f"warning: text of its documents may remain in {_shown(doc_search._path())} ({unsearched}): delete that file")
    log(f"delete {name}: done")
    return 0


def _shown(p: Path) -> str:
    """A path as the operator reads it: relative to the project when it is inside it."""
    return str(p.relative_to(PROJECT)) if p.is_relative_to(PROJECT) else str(p)


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink(missing_ok=True)


def _remove_git(name: str, found: Found) -> None:
    folder = INSTANCES / name
    if folder.exists():
        r = git("worktree", "remove", "--force", "--force", str(folder), check=False)   # twice: even a locked one
        if r.returncode != 0 and folder.exists():
            shutil.rmtree(folder)   # a half folder no worktree owns (or git refused): the archive has it
    git("worktree", "prune")
    if found.branch:
        git("branch", "-D", f"instance/{name}")

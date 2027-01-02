"""My tools: built-ins, plugins I (or my ancestors) wrote, and the supervisor's broker tools.

Every tool takes JSON arguments and returns text. A failing tool returns
"ERROR: ..." so I can adapt, instead of crashing the cycle.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import notices
from .facts import FACT_LINE, FACTS_MAX_CHARS, FACTS_SHOWN_CHARS, SOURCE, UNTIL, active_size, parse_date
from . import background, broker, clock, images, memory, personality, selfedit

MAX_RESULT_CHARS = 6000
MAX_OUTPUT_CHARS = 1_000_000
MAX_OUTPUT_FILES = 32
# My tool log is what the judge grades my cycles from: it keeps what I saw. It was once cut at 2,000
# characters while I saw 6,000, and the judge marked my read-backs of self/self.md "cut off" — unsupported.
LOG_CHARS = MAX_RESULT_CHARS
READ_MARKER_ROOM = 400     # what a cut read_file leaves for its continuation marker (path included)
DIGEST_MAX_CHARS = 1500
PLUGIN_TIMEOUT_S = 120

# Paths I may not overwrite with write_file: append-only history, files with their own
# validated tools, and files the supervisor writes about me.
PROTECTED = {
    "memory/journal.md": "the journal is append-only; it is written at the end of each cycle",
    "memory/facts.md": "use remember to add a fact, rewrite_facts to consolidate (dropped facts are archived)",
    "memory/facts-archive.md": "retired, expired and dropped facts are kept here; it is only appended to",
    "memory/digests.md": "use write_digest; digests are only appended to",
    "self/self.md": "use update_self_model",
    "self/personality.md": "use update_personality",
    "self/stats.md": "written by the supervisor from my measured results",
    "drive.md": "only the operator edits my drive; propose_drive_amendment during sleep",
    "memory/projects.jsonl": "use open_project and close_project",
    "memory/corrections.jsonl": "use record_correction at conversation writeup; close_correction in sleep",
    "memory/commitments.jsonl": "use commit_to for promises to the operator or another agent; "
                                "own plans go in goals/notes; sleep settles them",
    "config.env": "change a value with the supervisor's set_config(key, value) — the only way to change this "
                  "file, so the supervisor can tell my settings from the operator's",
}
PROTECTED_DIRS = {"notes/drive-proposals": "use propose_drive_amendment during sleep; the operator writes decisions",
                  ".git": "git internals",
                  "secrets": "my keys are handled by the supervisor: secret_set / secret_login / secret_list / secret_delete / account_new", "memory/episodes": "episodes are append-only records",
                  "logs": "logs are written by my runtime", "inbox": "the supervisor delivers messages here"}
# My records (the mind, beside self/'s own tools): write_file may not drop their lines unless I say replace.
RECORD_DIRS = ("notes", "memory", "self")
DOCS_DIR = ("notes", "docs")           # the documents the operator edits too
# The operator's folders I may read (shaft share <name> <folder>): each seen as shared/<label>/, written only where the
# operator lets me (SHAFT_SHARED_WRITE; the sandbox enforces it).
SHARED = "shared"
SHARED_READ_ONLY = "read-only: the operator lets you read this folder, not change it — write what you make from it to notes/"
SHARED_NONE = "I have no shared folder now: the operator has not given me one, or has taken it back"


def shared_folders(value: str | None) -> dict[str, Path]:
    """SHAFT_SHARED: a JSON object label -> folder (the supervisor's shared_env); a bare path from a supervisor
    older than v0.108.0 is one folder, labelled by its name."""
    value = (value or "").strip()
    if not value:
        return {}
    if not value.startswith("{"):
        path = Path(value).resolve()
        return {path.name or "root": path}
    try:
        data = json.loads(value)
    except ValueError:
        return {}
    return {str(k): Path(v).resolve() for k, v in data.items() if isinstance(v, str) and v and "/" not in str(k)} \
        if isinstance(data, dict) else {}


def writable_folders(value: str | None, shared: dict[str, Path]) -> set[str]:
    """SHAFT_SHARED_WRITE: a JSON list of the labels of `shared` I may also change; an older supervisor sets none."""
    try:
        data = json.loads(value or "[]")
    except ValueError:
        return set()
    return {label for label in data if isinstance(label, str) and label in shared} if isinstance(data, list) else set()


def _spec(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required if required is not None else list(properties)}}}


def coerce_args(args: dict, spec: dict | None) -> dict:
    """Arguments typed as the tool's schema declares them. Some models send every value as a string: on mimo
    (2026-10-28..30) each record_correction carried reopens "null" — not JSON null — and every one of 44 calls was
    refused, so the corrections ledger got no row; read_file's offset and finish_cycle's step came as "120" and "11".
    Only a string whose declared types rule out that string is converted; anything else is left for the tool to
    judge."""
    function = (spec or {}).get("function") or {}
    props = (function.get("parameters") or {}).get("properties") or {}
    out = dict(args)
    for key, value in args.items():
        declared = props.get(key) if isinstance(props, dict) else None
        if not isinstance(value, str) or not isinstance(declared, dict):
            continue
        if key == "reopens" and value == "none" and function.get("name") == "record_correction":
            continue  # explicit opt-out from automatic linking
        kinds = declared.get("type")
        kinds = [kinds] if isinstance(kinds, str) else list(kinds) if isinstance(kinds, list) else []
        text = value.strip()
        if "null" in kinds and text.lower() in ("null", "none"):
            out[key] = None
        elif "string" in kinds:
            continue
        elif "integer" in kinds and re.fullmatch(r"[+-]?\d+", text):
            out[key] = int(text)
        elif "number" in kinds and re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", text):
            out[key] = float(text)
        elif "boolean" in kinds and text.lower() in ("true", "false"):
            out[key] = text.lower() == "true"
    return out


S = {"type": "string"}
QUOTE = {"type": "boolean", "description": "true only to quote, on purpose, a notice my runtime adds to tool results "
                                           "(a write that holds one is refused otherwise; default false)"}
BUILTINS = [
    _spec("read_file", "Read a text file inside my own folder (paths are relative to it), or under shared/<folder>/ "
          "when the operator has given me folders to read.",
          {"path": S, "offset": {"type": "integer", "description": "start character, default 0"}}, ["path"]),
    _spec("write_file", "Create or overwrite a text file inside my own folder. Use it for notes/, "
          "skills/, plugins/, self/goals.md and my own code. Code changes are tested by the "
          "supervisor after the run and reverted if tests fail. It also writes under shared/<folder>/ where the "
          "operator lets me change files. It replaces the whole file: to add an "
          "entry to a log or record, use append_file. A write that would drop lines of a record in notes/, "
          "memory/ or self/ is refused unless replace is true.",
          {"path": S, "content": S,
           "replace": {"type": "boolean", "description": "true only to replace a notes/, memory/ or self/ record on "
                       "purpose, dropping lines it holds now (default false)"},
           "quote": QUOTE}, ["path", "content"]),
    _spec("append_file", "Add text to the end of a text file inside my own folder, or under a shared/<folder>/ I may change "
          "(created if missing) — "
          "the safe way to add a dated entry to a running record such as a notes/ log; nothing already "
          "in the file can be lost.", {"path": S, "content": S, "quote": QUOTE}, ["path", "content"]),
    _spec("list_files", "List files under a directory of my folder (or of shared/, the operator's folders, when I "
          "have any).", {"path": S}, []),
    _spec("rewrite_facts", "Consolidate memory/facts.md (in my sleep): give the whole new list — duplicates "
          "merged, trivial facts dropped, what still matters kept; retire contradictions with "
          "remember(supersedes=...) or sleep-only retire_fact — one per line as "
          "'- [YYYY-MM-DD HH:MM] fact' (keep its date and '(src: …)'). For momentary facts, put "
          "' (until: YYYY-MM-DD)' before the source. Keep to 6,000 characters. Dropped facts stay searchable "
          "in memory/facts-archive.md.", {"facts": S}),
    _spec("write_digest", "Add today's digest (in my sleep): a short summary, at most 1,500 characters, of "
          "what happened since my last sleep and what it means — what my future self needs once these "
          "journal entries are no longer in view. Kept in memory/digests.md; recent digests are shown to me.",
          {"text": S, "quote": QUOTE}, ["text"]),
    _spec("search_memory", "Search everything I remember (journal, facts, notes, conversations, corrections) "
          "and return the most relevant passages with their dates.",
          {"query": S, "k": {"type": "integer", "description": "max results, default 5"}}, ["query"]),
    _spec("remember", "Store a fact in memory/facts.md with its source: log:<episode ts>[#step], "
          "web:<url> seen in this run, operator, instance:<name>, or inferred. Optional supersedes names "
          "one current fact by its date stamp and optional opening words; it is archived with both dates. "
          "For momentary news like an appointment or delivery, set until to the last day it matters (YYYY-MM-DD). "
          "Omit until for lasting rules, preferences and durable facts.",
          {"fact": S, "source": S, "supersedes": S, "until": S}, ["fact", "source"]),
    _spec("update_self_model", "Replace my self-model (self/self.md) with a complete new version "
          "starting with '# '. Include everything I want to keep. For operator claims supply source=operator and "
          "checked_with=log:<episode ts> or record:<JSON arguments>/history:<JSON arguments> from a successful "
          "call in this run, or mark each new line as operator's hypothesis, not verified (YYYY-MM-DD).",
          {"text": S, "source": S, "checked_with": S}, ["text"]),
    _spec("update_personality", "Rewrite one layer of self/personality.md. 'surface' = current "
          "interests, opinions, moods (changes freely). 'core' = values and temperament (changes "
          "rarely; the supervisor refuses core changes made too soon after the last one). Every "
          "bullet must cite the journal entry that supports it, like [2026-10-12 14:03].",
          {"layer": {"type": "string", "enum": ["core", "surface"]}, "text": S}),
]


# Shown only when my model sees images (SHAFT_VISION, PLAN-vision.md): the image follows the tool results.
VIEW_IMAGE = _spec("view_image", "Look at an image file (JPEG, PNG, GIF or WebP) in my folder — a photo the operator "
                   "attached (attachments/…), a mail attachment (mail/…), a file in shared/<folder>/. The image is shown to "
                   "me right after the tool results.", {"path": S, "zone": {
                       "type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                       "description": "[x, y, width, height] as fractions of the upright image, from the top left. "
                                      "Cut from the original to read small text. Leave a little room around the target."}},
                   ["path"])


WEB_READS = ("fetch_page", "http_request", "run")   # the tools whose successful result is a page I saw (remember web:)

# Handoff evidence (#104), from BUILTINS and the supervisor's broker registry. Plugins and shell runs are opaque:
# record the successful invocation, never infer that the work claimed in its prose happened.
STATE_CHANGING = frozenset({
    "write_file", "append_file", "rewrite_facts", "write_digest", "remember", "update_self_model",
    "update_personality", "commit_to", "settle_commitment", "close_surprise", "send_message", "run",
    "secret_set", "secret_login", "secret_delete", "account_new", "delegate_coding", "set_config", "trial", "mail_attachment", "mail_draft", "mail_draft_update", "drive_download",
    "calendar_create", "calendar_move", "calendar_respond", "withdraw_held", "cloud_command",
    "wait_for", "wait_close",
})


# The built-ins that write my mind files: each runs under state.mind_lock, so replies of mine running at once write
# them one at a time (a rewrite of facts.md beside a remember kept only one of the two).
MIND_WRITES = frozenset({"write_file", "append_file", "remember", "retire_fact", "rewrite_facts", "write_digest",
                         "update_self_model", "update_personality", "commit_to"})


# The writes that replace what I may have read, or make a deleted document again (Toolbox._doc_moved, _moved_beside).
CHECKED_WRITES = frozenset({"write_file", "append_file", "rewrite_facts", "update_self_model", "update_personality"})
WHOLE_IN_PROMPT = ("memory/facts.md", "self/self.md", "self/personality.md")


def completed(entries: list[dict], plugins: dict) -> list[str]:
    """At most eight successful state-changing calls, with bounded argument summaries from the log alone."""
    from . import surprises   # imported here: surprises reads episodes, which this module's callers write
    out = []
    for entry in entries:
        name, result = entry.get("tool"), entry.get("result", "")
        if not isinstance(result, str) or result.startswith("(held, not run yet)") or (
                (surprises.flag(result) or ("",))[0] in ("error", "refused", "nonzero_exit", "stderr_on_success",
                                                         "http_error")):
            continue   # the same failure shapes the surprise rule counts: a failed write did not happen
        raw = str(entry.get("args") or "{}")
        try:
            args = json.loads(raw)
        except ValueError:
            args = {}   # for_log may have cut the arguments; ordinary writers are still evidence
        if not isinstance(args, dict):
            args = {}
        changes = name in STATE_CHANGING or name in plugins
        if name == "http_request":
            changes = str(args.get("method", "GET")).upper() not in ("GET", "HEAD", "OPTIONS") or bool(args.get("save_to"))
        elif name == "history":
            changes = bool(args.get("save_as"))
        if not changes:
            continue
        summary = (json.dumps({k: str(v)[:80] for k, v in args.items()}, ensure_ascii=False) if args else raw)
        out.append(f"{name}: {' '.join(summary.split())[:240]}")
        if len(out) == 8:
            break
    return out


GOES_ON_LIMIT = 10     # calls of one answer after a refused write (Toolbox.begin_step)


class Toolbox:
    def __init__(self, root: Path, extra: list[dict] | None = None):
        self.root = Path(root).resolve()
        self.shared = shared_folders(os.environ.get("SHAFT_SHARED"))   # label -> the operator's folder
        self.writable = writable_folders(os.environ.get("SHAFT_SHARED_WRITE"), self.shared)   # labels I may also change
        self.extra = extra or []          # control tools owned by the caller (e.g. finish_cycle)
        # What discovery could not load, with why: shown in the tool list (describe) instead of dropped silently —
        # a malformed manifest or a broker error once left a tool missing with no word of it (2026-10-31).
        self.problems: list[str] = []
        self.plugins = self._discover_plugins()
        self.remote = self._discover_broker()
        self.stepping = self.together = False     # the agent loop runs my calls; several of them in one answer (begin_step)
        self.just_read: dict[str, tuple[str, int | None]] = {}    # file -> digest, when: read in this answer (_saw)
        self.parts: dict[str, tuple[str, int]] = {}      # a long file read in parts -> its digest, how far I have read
        self.told: dict[str, int] = {}        # such a file, a write of this version refused -> calls of this answer since
        self.gone: dict[str, int] = {}        # a deleted document, a write of it refused -> calls of this answer since
        self.began, self.paused_at = time.time_ns(), 0        # when I last waited for a conversation: it may have written
        self.log: list[dict] = []
        self.read_at: dict[str, int] = {}     # such a file outside notes/docs/ -> when I read it (background.overlapped)
        self.docs_seen: dict[str, str] = {}   # file -> its digest when I last read or wrote it in this run
        self.cycles_inbox: set[str] = set()  # inbox messages this reply was told my running cycle has (background.at_work)
        self.shown: list[tuple[Path, tuple | None]] = []  # images and zones to send after the results
        self.commit_source = ""           # "cycle" or "talk" where commit_to is offered (COMMITMENTS on), else ""
        self.commit_talk_id = ""   # the conversation open now: what makes a promise there one to the operator
        self.commit_inbox: list[str] = []   # this live cycle's inbox: an operator message there sources a promise (#238)
        self.turn = 0                     # which of my replies is running (agent.run): a hold is read in a later one
        self.corrections_searched = False   # search_corrections ran since my last message to the operator (#11)
        self.corrections_held: int | None = None   # the reply in which a message to him was held with my corrections

    # -- discovery ---------------------------------------------------------------
    def _discover_plugins(self) -> dict[str, dict]:
        found: dict[str, dict] = {}
        base = self.root / "plugins"
        from . import corrections   # it builds its spec with _spec, from this module
        taken = {t["function"]["name"] for t in BUILTINS + [corrections.SEARCH]}
        for manifest in sorted(base.glob("*/plugin.json")) if base.is_dir() else []:
            where = f"plugins/{manifest.parent.name}"
            try:
                spec = json.loads(manifest.read_text())
                if not isinstance(spec, dict):
                    raise ValueError("plugin.json must be a JSON object")
                name = spec["name"]
                if name in taken:
                    raise ValueError(f"name {name!r} is taken by a built-in tool")
                if name != manifest.parent.name:
                    raise ValueError(f"name {name!r} differs from its folder {manifest.parent.name!r}")
                parameters = spec.get("parameters", {})
                if not isinstance(parameters, dict):
                    raise ValueError("parameters must be a JSON object")
                found[name] = _spec(name, spec["description"], parameters.get("properties", {}),
                                    parameters.get("required", []))
            except KeyError as e:
                self.problems.append(f"{where} (plugin.json has no {e.args[0]!r})")
            except Exception as e:   # never a crash of the run, never silence
                self.problems.append(f"{where} ({type(e).__name__}: {e})"[:300])
        return found

    def _discover_broker(self) -> dict[str, dict]:
        if not broker.available():
            return {}
        try:
            return {t["function"]["name"]: t for t in broker.tools()}
        except Exception as e:
            self.problems.append(f"the supervisor's tools ({type(e).__name__}: {e})"[:300])
            return {}

    def _builtins(self) -> list[dict]:
        from . import commitments, corrections   # they build their specs with _spec, from this module
        return (BUILTINS + [corrections.SEARCH] + ([VIEW_IMAGE] if images.vision() else [])
                + ([commitments.COMMIT_TO] if self.commit_source else []))

    def specs(self) -> list[dict]:
        return self._builtins() + list(self.plugins.values()) + list(self.remote.values()) + self.extra

    def describe(self) -> str:
        groups = [("built-in", [t["function"]["name"] for t in self._builtins()]),
                  ("my plugins", list(self.plugins)), ("supervisor", list(self.remote))]
        if self.extra:
            groups.append(("extra", [t["function"]["name"] for t in self.extra]))
        return "; ".join(f"{label}: {', '.join(names) or '(none)'}" for label, names in groups) + self.not_loaded()

    def not_loaded(self) -> str:
        return f"; not loaded: {'; '.join(self.problems)}" if self.problems else ""

    def spec_of(self, name: str) -> dict | None:
        return next((s for s in self.specs() if s["function"]["name"] == name), None)

    # -- execution ---------------------------------------------------------------
    def run(self, name: str, raw_args: str) -> str:
        started = datetime.now()
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
            args = coerce_args(args, self.spec_of(name))
            result = self._not_mine_to_save(name, args) or self._dispatch(name, args)
        except Exception as e:  # a tool failure must never kill the cycle
            result = f"ERROR: {type(e).__name__}: {e}"
        if len(result) > MAX_RESULT_CHARS:
            total = len(result)
            try:
                folder = self._path(".tmp/outputs", for_write=True)
                folder.mkdir(parents=True, exist_ok=True)
                old = sorted(folder.glob("output-*.txt"), key=lambda p: p.lstat().st_mtime)
                for index, path in enumerate(old):
                    if index > len(old) - MAX_OUTPUT_FILES and datetime.now().timestamp() - path.lstat().st_mtime < 86400:
                        continue
                    path.unlink()
                # errors="replace": a broker result decoded from JSON may hold a lone surrogate, which strict
                # UTF-8 refuses (one character stays one character, so the offsets below still line up).
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", errors="replace", prefix="output-",
                                                 suffix=".txt", dir=folder, delete=False) as saved:
                    saved.write(result[:MAX_OUTPUT_CHARS])
                rel = Path(saved.name).relative_to(self.root).as_posix()
                cap = f"; storage cap: first {MAX_OUTPUT_CHARS} chars saved" if total > MAX_OUTPUT_CHARS else ""
                marker = (f"\n[... truncated, {total} chars total{cap}; saved to {rel}. "
                          f"Read the rest with read_file({rel!r}, offset={MAX_RESULT_CHARS - READ_MARKER_ROOM})]")
            except Exception as e:   # outside the dispatch's own catch: a failed save must not kill the cycle
                marker = f"\n[... truncated, {total} chars total; could not save output: {type(e).__name__}: {str(e)[:200]}]"
            result = result[:MAX_RESULT_CHARS - READ_MARKER_ROOM] + marker
        self.log.append({"tool": name, "args": for_log(_loggable(name, raw_args)), "result": result,   # what I saw
                         "seconds": round((datetime.now() - started).total_seconds(), 2)})
        return result

    def _not_mine_to_save(self, name: str, args: dict) -> str:
        """Why this write is refused: it would save my runtime's words as a file's own (notices.py), or ""."""
        declared = self.plugins[name]["function"]["parameters"].get("properties", {}) if name in self.plugins else {}
        can_quote = name in notices.QUOTES or (declared.get("quote") or {}).get("type") == "boolean"    # a plugin's own
        if can_quote and str(args.get("quote")).lower() == "true":
            return ""
        if name in self.plugins or name in notices.KEPT:
            texts = notices.strings(args)
        elif name not in notices.WRITTEN or (name == "run" and notices.only_searches(str(args.get("command") or ""))):
            return ""
        else:
            texts = [str(args[k]) for k in notices.WRITTEN[name] if args.get(k)]
            if name == "run":
                texts = [t for text in texts for t in notices.in_command(text)]
        before = ""
        if (replaced := args.get("path") if name == "write_file" else notices.REPLACED.get(name)) and texts:
            path = self._path(str(replaced), for_write=name == "write_file")
            before = path.read_text(errors="replace") if path.is_file() else ""
        if name == "run" and any(notices.added(text) for text in texts):
            before = self._named_in(texts[0], str(args.get("cwd") or "."))         # a command may give a file back whole, with the notice it held
        for text in texts:
            if said := notices.added(text, before):
                what = f"it holds a notice my runtime added to a tool result, not the file's own words: {said[:60]!r}…"
            elif any(e["result"].startswith("ERROR") and e["result"].strip() == text.strip() for e in self.log):
                what = "it is the error a call returned, not a file's words."
            else:
                continue
            how = ("If I mean to quote it, call again with quote=true." if can_quote else
                   "If I mean to quote it, quote a part of it, or put it in a file with write_file and quote=true.")
            return (f"ERROR: not written: {what} Nothing was changed. Take it out; for a result that was cut, read the "
                    f"rest first. {how}")
        return ""

    def _named_in(self, command: str, cwd: str = ".", most: int = 20, looks: int = 500) -> str:
        """What the files of mine that a command, run in the folder `cwd`, names hold now."""
        held = []
        quoted = [a or b for a, b in re.findall(r"""'([^'\n]{1,300})'|"([^"\n]{1,300})\"""", command)]       # a name with a space
        written = [a or b or c for a, b, c in re.findall(r""">[ \t]{0,9}(?:'([^'\n]{1,300})'|"([^"\n]{1,300})\"|([\w./~-]+))""", command)]
        bare = sorted((w.rstrip(".") for w in re.findall(r"[\w./~-]+", command)), key=lambda w: 0 if "/" in w else 1 if "." in w else 2)
        words = list(dict.fromkeys(w for w in (*list(dict.fromkeys(written))[:looks // 4], *list(dict.fromkeys(quoted))[:looks // 4], *bare) if w))      # likeliest first
        for word in words[:looks]:
            try:
                path = self._path(str(Path(cwd) / word))
                if path.is_file() and path.stat().st_size <= 1_000_000:
                    held.append(path.read_text(errors="replace"))
            except (OSError, ValueError):       # not a file I may read: nothing of it counts
                continue
            if len(held) == most:
                break
        return "\n".join(held)

    def _dispatch(self, name: str, args: dict) -> str:
        builtin = getattr(self, f"_t_{name}", None)
        if builtin and name in {t["function"]["name"] for t in self._builtins()}:
            if name in MIND_WRITES:     # in line with my other replies' writes (state.mind_lock)
                with self.my_change():
                    return builtin(**args)
            return builtin(**args)
        if name in self.plugins:
            return self._run_plugin(name, args)
        if name in self.remote:
            to_operator = name == "send_message" and str(args.get("to", "")).strip().lower() == "operator"
            if to_operator and (hold := self._corrections_first(args)):
                return hold
            result = broker.call(name, **args)
            if to_operator and not str(result).startswith("ERROR"):
                self.corrections_searched = False   # delivered: the next message to him needs its own look
            return result
        return f"ERROR: unknown tool {name!r}. Available: {self.describe()}"

    def _path(self, rel: str, for_write: bool = False) -> Path:
        parts = Path(rel).parts
        if parts and parts[0] == SHARED and not self.shared and not (self.root / SHARED).exists():
            # Not an empty folder or a missing file: say there is none (with the grant just taken back, "(empty)"
            # and "No such file" left me checking the same path again and again).
            raise PermissionError(SHARED_NONE)
        if self.shared and parts and parts[0] == SHARED:
            if len(parts) == 1 or parts[1] not in self.shared:
                raise PermissionError(f"{rel!r}: shared/ holds {self._shared_list()} — give shared/<folder>/…")
            if for_write and parts[1] not in self.writable:
                raise PermissionError(f"{rel}: {SHARED_READ_ONLY}")
            base = self.shared[parts[1]]
            path = base.joinpath(*parts[2:]).resolve()
            if path != base and base not in path.parents:
                raise PermissionError(f"{rel!r} is outside the shared folder")
            return path
        path = (self.root / rel).resolve()
        if path != self.root and self.root not in path.parents:
            raise PermissionError(f"{rel!r} is outside my folder")
        if path == self.root / "secrets" or self.root / "secrets" in path.parents:   # not even reading
            raise PermissionError(f"{rel}: {PROTECTED_DIRS['secrets']}")
        if for_write:
            r = path.relative_to(self.root).as_posix()
            if r in PROTECTED:
                raise PermissionError(f"{r}: {PROTECTED[r]}")
            for d, why in PROTECTED_DIRS.items():
                if r == d or r.startswith(d + "/"):
                    raise PermissionError(f"{r}: {why}")
        return path

    def _t_view_image(self, path: str, zone=None) -> str:
        if zone is not None:
            zone = images.validate_zone(zone)
        target = self._path(path)
        if not images.is_image(target):
            raise ValueError(f"{path}: not a JPEG, PNG, GIF or WebP file")
        if not target.is_file():
            raise FileNotFoundError(f"{path}: no such file")
        if len(self.shown) >= images.MAX_SHOWN:
            raise ValueError(f"at most {images.MAX_SHOWN} images per step; look at the rest next step")
        size = target.stat().st_size
        self.shown.append((target if zone is None else self._full_size(target), zone))
        return f"{images.named(path, zone)}: shown below ({size // 1024} KB)."

    def _full_size(self, light: Path) -> Path:
        """The full-size copy of a photo sent light while talking (it arrives after the message and is kept for a
        month): a zone is cut from it when it is there. Same name, same framing, so a zone means the same place."""
        full = light.parent / "original" / light.name
        batches = self.root / "attachments" / "from-operator"
        if light.parent.parent == batches and full.is_file() and full.resolve() == full:
            return full
        return light

    def _t_read_file(self, path: str, offset: int = 0) -> str:
        """A cut read says how much is left and the call that reads on: a plain cut at 6,000 characters read as
        the whole file (2026-10-31). The marker fits within MAX_RESULT_CHARS, so run() never cuts it off."""
        target = self._path(path)
        data = target.read_bytes()
        offset = int(offset)
        digest, key, at = hashlib.sha256(data).hexdigest(), str(target), time.time_ns()
        if self._is_doc(target) and offset != 0:   # two pages of two versions are no version at all
            start = (self.parts.get(key) or self.just_read.get(key) or (self.docs_seen.get(key, digest),))[0]
            if start != digest:
                return f"ERROR: {path} changed since you read its start: read it again from offset 0."
        text = data.decode(errors="replace").replace("\r\n", "\n").replace("\r", "\n")   # as read_text
        offset = max(0, len(text) + offset if offset < 0 else offset)   # a negative offset reads the tail
        whole = len(text) - offset <= MAX_RESULT_CHARS
        end = len(text) if whole else offset + MAX_RESULT_CHARS - READ_MARKER_ROOM
        self._read_to(key, digest, offset, end, len(text), at)
        if whole:
            return text[offset:] or "(empty)"
        return (text[offset:end] + f"\n[… {len(text) - end} more characters; read_file({path!r}, offset={end})]")

    def begin_step(self, calls: int, goes_on: bool = False) -> bool:
        """The agent loop is about to run this many calls of one answer of the model (`goes_on`: more of the answer
        before, which a plan's channel hands over call by call). What the answer before read is seen now; what this
        one reads is not, until the next (_saw). A channel that never says an answer is over must not refuse a write
        for good: a version I was told of counts after GOES_ON_LIMIT more calls. True: a write refused before may be right now."""
        if goes_on:
            self.told = {key: n + 1 for key, n in self.told.items() if key in self.just_read}
            seen = [key for key, n in self.told.items() if n > GOES_ON_LIMIT]
        else:
            seen = list(self.just_read)
        gone = {key: n + 1 for key, n in self.gone.items() if goes_on and n < GOES_ON_LIMIT}
        told = any(key in self.told for key in seen) or len(gone) < len(self.gone)     # deleted: right if asked again
        self.gone = gone
        for key in seen:
            self.docs_seen[key], at = self.just_read.pop(key)
            self.told.pop(key, None)
            if at is not None:
                self.read_at[key] = at
        self.stepping, self.together = True, calls > 1 or (goes_on and self.together)
        return told

    def _read_to(self, key: str, digest: str, start: int, end: int, size: int, at: int) -> None:
        """I read this version from `start` to `end`. It counts as read once I have all of it, from its start on: a long
        file's first part counted as the whole, and an edit further down was overwritten unseen."""
        if digest not in (self.docs_seen.get(key), (self.just_read.get(key) or ("",))[0]):
            had, to = self.parts.setdefault(key, (digest, 0))      # a look at its end leaves a trace too
            if had != digest:            # an older one, never read whole, is still what I may write from
                self.docs_seen.setdefault(key, "")
                self.read_at.setdefault(key, self.began)
            to = max(to, end) if had == digest and start <= to else end if start == 0 else None
            if to is None:             # a look further on: what I have of its start stays as it was
                return
            if to < size:
                self.parts[key] = digest, to
                return
        elif start:
            return
        self._saw(key, digest, at)

    def _saw(self, key: str, digest: str, at: int | None = None) -> None:
        """I read this version. A rewrite in the same answer was chosen before the read came back: a cycle asked for a
        note and for its rewrite at once, and an edit a reply had made in between was lost as if seen. So a version
        other than the one I knew counts from the next answer on. The first version I read counts at once when the
        calls come one by one: a script may read a file and rewrite it from what it read."""
        self.parts.pop(key, None)
        known = self.docs_seen.get(key)
        if self.just_read.get(key, (digest,))[0] != digest:
            self.told.pop(key, None)       # I was told of an older version
        if self.stepping and known != digest and (self.together or known is not None or key in self.gone):
            self.just_read[key] = (digest, at)
            return
        self.just_read.pop(key, None)
        self.docs_seen[key] = digest
        if at is not None:
            self.read_at[key] = at

    def _read_too_late(self, target: Path) -> str:
        key, now = str(target), hashlib.sha256(target.read_bytes()).hexdigest()
        if key in self.parts and self.parts[key][0] == now and self.parts[key][1]:
            return (f"I have read only its first {self.parts[key][1]} characters: read on with read_file, offset={self.parts[key][1]}, "
                    "to its end, put your change into the text as it is now, and write it again.")
        if key in self.just_read and self.just_read[key][0] == now:
            self.told.setdefault(key, 0)
            return ("What read_file returned in this same step is newer than what I chose this write from. Put your change into "
                    "that text, and write it in your next step.")
        return "Read it with read_file, put your change into the text as it is now, and write it again."

    def _is_doc(self, target: Path) -> bool:
        """A file the operator may edit too: a document (notes/docs/), or one in a folder of theirs I may change."""
        if any(target.is_relative_to(self.shared[label]) for label in self.writable):
            return True
        return target.is_relative_to(self.root) and target.relative_to(self.root).parts[:2] == DOCS_DIR

    @contextlib.contextmanager
    def my_change(self):
        """Around a write of mine to them: a version I knew, or read in this answer, becomes the one I leave."""
        from .state import mind_lock
        with mind_lock(self.root):
            before = self.mind_now()
            try:
                yield
            finally:
                for path, digest in self.mind_now().items():
                    if self.docs_seen.get(path) == before[path]:
                        self.docs_seen[path] = digest
                    if path in self.just_read and self.just_read[path][0] == before[path]:
                        self.just_read[path] = (digest, self.just_read[path][1])

    def mind_now(self) -> dict[str, str]:
        """The digests of the files my prompt shows and a tool of mine rewrites whole ("": no such file)."""
        paths = [(self.root / rel).resolve() for rel in WHOLE_IN_PROMPT]      # as read_file knows them
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "" for p in paths}

    def saw_mind(self, digests: dict[str, str] | None = None, at: int | None = None) -> None:
        """My prompt is of the version they have now, or had `at` (time.time_ns) with `digests`, taken before it was
        written. A kept prompt keeps its own: each reply has a new toolbox."""
        at = time.time_ns() if at is None else at
        for path, digest in (self.mind_now() if digests is None else digests).items():
            self.docs_seen[path], self.read_at[path] = digest, at
            for older in (self.just_read, self.parts):
                older.pop(path, None)

    def _moved_beside(self, target: Path, path: str) -> str | None:
        """Why this file, not a document, may not be rewritten now: I read it, and another run of mine changed it since."""
        target = target.resolve()
        key = str(target)
        seen = self.docs_seen.get(key)
        if (seen is None and key not in self.just_read and key not in self.parts) or not target.is_file() \
                or seen == hashlib.sha256(target.read_bytes()).hexdigest():
            return None
        since = self.read_at.get(key, 0) if seen is not None else self.began     # first read beside this write: chosen from my prompt
        if self.paused_at < since and not background.overlapped(self.root, since):
            return None
        return (f"ERROR: not written. {path} changed since I last read it, by another run of mine. "
                + self._read_too_late(target))

    def _doc_moved(self, target: Path, path: str) -> str | None:
        """Why this document may not be rewritten now. I write it whole: from a copy older than the operator's last
        edit, that edit was undone (2026-12-11)."""
        key = str(target)
        if not self._is_doc(target):
            return self._moved_beside(target, path)
        if not target.is_file():
            if any([had.pop(key, None) for had in (self.docs_seen, self.just_read, self.parts)]) or key in self.gone:
                if self.stepping:          # for all of this answer: its next write was chosen before I was told
                    self.gone.setdefault(key, 0)
                return (f"ERROR: not written. {path} is gone since you read it: the operator may have deleted it. Write it "
                        "again only if it should be there.")
            return None
        seen = self.docs_seen.get(key)
        if seen == hashlib.sha256(target.read_bytes()).hexdigest():
            return None
        now, part = hashlib.sha256(target.read_bytes()).hexdigest(), self.parts.get(key)
        why = ("changed since you last read it (the operator edits it too)" if seen is not None or (part and part[0] != now) else
               f"may hold the operator's edits, and you have not read {'all of it' if part and part[1] else 'it in this run'}")
        return f"ERROR: not written. {path} {why}. " + self._read_too_late(target)

    def _t_write_file(self, path: str, content: str, replace: bool = False, quote: bool = False) -> str:
        target = self._path(path, for_write=True)
        old = target.read_text(errors="replace").splitlines() if target.is_file() else []
        kept = set(content.splitlines())
        gone = [l for l in old if l.strip() and l not in kept]
        mine = target.is_relative_to(self.root)      # else in a folder of the operator's (_path)
        record = mine and target.relative_to(self.root).parts[0] in RECORD_DIRS
        if gone and record and replace is not True and str(replace).lower() != "true":
            # 2026-10-16 03:59: I meant to add an audit entry and wrote it with write_file over my 546 KB trend
            # record; the report after the write said 2,067 lines were gone, but they already were. Refused first.
            return (f"ERROR: not written. {path} has {len(old)} lines and this write would drop {len(gone)} of "
                    f"them, e.g. {gone[0][:120]!r}. To add an entry, use append_file. To replace this record on "
                    f"purpose, call write_file again with replace=true.")
        if moved := self._doc_moved(target, path):
            return moved
        target.parent.mkdir(parents=True, exist_ok=True)
        key, at = str(target), time.time_ns()
        target.write_text(content)
        self.docs_seen[key], self.read_at[key] = hashlib.sha256(content.encode()).hexdigest(), at     # of a file I never read too
        for older in (self.just_read, self.parts):     # what I read before this write is no longer the newest
            older.pop(key, None)
        if not gone:
            return f"wrote {len(content)} chars to {path}"
        if not mine:     # history() keeps my folder only
            return (f"wrote {len(content)} chars to {path}: the file now contains exactly what you wrote. {len(gone)} earlier "
                    f"line(s) are no longer in it, e.g. {gone[0][:120]!r}. No old version of it is kept: if that was not "
                    "intended, put them back from what you read.")
        # I once rewrote a running record and silently dropped its earlier entries: say what went — and say
        # first that the write is complete ("N lines are gone" alone read as "only N lines were replaced").
        return (f"wrote {len(content)} chars to {path}: the file now contains exactly what you wrote "
                f"({len(content.splitlines())} lines). Compared with before, {len(gone)} earlier line(s) are no "
                f"longer in it, e.g. {gone[0][:120]!r}. If that was not intended, the old version is in "
                f"history(path={path!r}): history(commit=<id>, path={path!r}, save_as=<new path>) writes it back "
                f"whole for you to check and put in place; append_file adds without replacing.")

    def _t_append_file(self, path: str, content: str, quote: bool = False) -> str:
        target = self._path(path, for_write=True)
        if not target.exists() and (deleted := self._doc_moved(target, path)):
            return deleted
        target.parent.mkdir(parents=True, exist_ok=True)
        before_bytes = target.read_bytes() if target.is_file() else b""
        before = before_bytes.decode(errors="replace")
        key, digest = str(target), hashlib.sha256(before_bytes).hexdigest()
        known, at = not target.exists() or self.docs_seen.get(key) == digest, time.time_ns()
        read, part = self.just_read.get(key), self.parts.get(key)
        sep = "" if not before or before.endswith("\n") else "\n"
        addition = sep + content + ("" if content.endswith("\n") else "\n")
        with target.open("a") as f:
            f.write(addition)
        now = hashlib.sha256(before_bytes + addition.encode()).hexdigest()     # not the file: another may have written too
        if known:
            self.docs_seen[key], self.read_at[key] = now, at
        elif not (read or part):          # I know this version is there, and nothing of what it says
            self.parts[key] = (now, 0)
        if part and part[0] == digest:
            self.parts[key] = (now, part[1])
        if read and read[0] == digest:
            self.just_read[key] = (now, read[1])
            self.told.pop(key, None)
        return f"appended {len(content)} chars to {path}"

    def _shared_list(self) -> str:
        return ", ".join(f"{SHARED}/{label}/" + (" (I may change it)" if label in self.writable else "")
                         for label in self.shared)

    def _t_list_files(self, path: str = ".") -> str:
        if self.shared and Path(path).parts == (SHARED,):   # the folders themselves: shared/ is no folder of its own
            return "\n".join(f"{SHARED}/{label}/ (the operator's folder, {'which I may change' if label in self.writable else 'read-only'}: "
                             f"list_files {SHARED}/{label})"
                             for label in self.shared)
        base = self._path(path)
        top, prefix = self.root, ""
        parts = Path(path).parts
        if self.shared and parts[:1] == (SHARED,):   # the folder its label names (_path checked it), even one inside another
            top, prefix = self.shared[parts[1]], f"{SHARED}/{parts[1]}/"
        skip = {".git", "__pycache__", ".tmp", "logs", "secrets"}
        # Tens of thousands of files (an environment, a browser profile's caches): listed, not walked.
        bulky = {".venv", ".uv", ".browser"} - set(base.relative_to(top).parts)
        rows = []
        for here, dirs, files in os.walk(base) if not skip & set(base.relative_to(top).parts) else ():
            rel = Path(here).relative_to(top)
            dirs[:] = sorted(d for d in dirs if d not in skip)
            for d in [d for d in dirs if d in bulky]:
                dirs.remove(d)
                rows.append(prefix + (rel / d).as_posix() + "/ (not listed: list_files " + (rel / d).as_posix() + ")")
            rows += [prefix + (rel / d).as_posix() + "/" for d in dirs]
            rows += [prefix + (rel / f).as_posix() for f in sorted(files)]
        rows.sort()
        if self.shared and base == self.root:
            rows.append(f"{SHARED}/ (the operator's folders, read-only{' unless marked' if self.writable else ''}: "
                        f"{self._shared_list()}; list_files {SHARED})")
        return "\n".join(rows[:400]) or "(empty)"

    def _t_search_corrections(self, query: str, k: int = 3) -> str:
        from . import corrections
        result = corrections.found(self.root, query, min(max(1, int(k)), 10))
        self.corrections_searched = self.corrections_searched or bool(str(query).strip())
        return result

    def _corrections_first(self, args: dict) -> str | None:
        """A message to the operator waits for a search of my corrections (#11): a quarter of his corrections
        reopened one I had closed, and I asked him for what I could have looked up. Unless search_corrections ran
        since my last delivered message to him, the message is held, not sent, with the corrections closest to its
        text; sending it again in a later reply sends it. Never held when no correction is recorded or the ledger
        cannot be read."""
        from . import cards, corrections
        if self.corrections_searched:
            return None
        if self.corrections_held is not None and self.corrections_held != self.turn:
            self.corrections_held = None   # held in an earlier reply, so I have read what it showed
            return None
        if self.corrections_held is not None:
            return (f"{cards.HELD} A message to the operator was held earlier in this reply with my corrections; "
                    "read them first, then send in my next reply.")
        try:
            shown = corrections.found(self.root, str(args.get("text", "")))
        except Exception:   # a ledger or search that fails must never stop a message
            return None
        if shown == corrections.NONE_RECORDED:
            return None
        self.corrections_held = self.turn
        return (f"{cards.HELD} {corrections.HOLD_LINE} (searched on its text):\n{shown}\nIf one already answers or "
                "rules out what this message asks, suggests or claims, change it. Otherwise send it again in my next "
                "reply, saying in it what I found or that none applies.")

    def _t_search_memory(self, query: str, k: int = 5) -> str:
        hits = memory.search(self.root, query, k=k)
        # Say how it searched every time, not only when meaning search fails: when it worked and said nothing, I
        # used it daily and still wrote in my self-model that I had "no embeddings".
        note = f"(searched by {memory.mode})\n\n" if memory.mode else ""
        return note + ("\n\n".join(f"[{h.source}] {h.text}" for h in hits) or "nothing relevant found")

    def _remember_source(self, source: str) -> bool:
        if source in ("operator", "inferred") or re.fullmatch(r"instance:[a-z0-9][a-z0-9_-]*", source):
            return True
        if source.startswith("web:"):
            # An observation only if this run fetched that very URL and the fetch worked: a URL mentioned in an
            # argument, a search snippet or a failed request is not something I saw (Codex review, 2026-10-26).
            url = source[4:]
            if not re.fullmatch(r"https?://[^\s/]+(?:/[^\s]*)?", url):
                return False
            normalize = lambda u: re.sub(r"^https?://", "", u).rstrip("/")
            for entry in self.log:
                result = str(entry.get("result", ""))
                if entry.get("tool") not in WEB_READS or result.startswith("ERROR") or re.match(r"HTTP [45]\d\d", result):
                    continue
                if entry["tool"] == "run" and not result.startswith("exit 0"):
                    continue
                try:
                    args = json.loads(entry.get("args") or "{}") or {}
                    fetched = [str(args.get("url", ""))] if entry["tool"] != "run" else \
                        re.findall(r"https?://[^\s\"'<>]+", str(args.get("command", "")))
                except (ValueError, AttributeError):
                    continue
                if any(f and normalize(f) == normalize(url) for f in fetched):
                    return True
            return False
        if not source.startswith("log:"):
            return False
        stamp, sep, step = source[4:].partition("#")
        try:
            datetime.fromisoformat(stamp)
        except ValueError:
            return False
        if not re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", stamp) or (
                sep and not re.fullmatch(r"[1-9][0-9]*", step)):
            return False
        for path in sorted((self.root / "memory" / "episodes").glob("*.jsonl")):
            for line in path.read_text(errors="replace").split("\n"):
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                ts = rec.get("ts", "") if isinstance(rec, dict) else ""
                if isinstance(ts, str) and (ts.replace("T", " ") == stamp.replace("T", " ") or
                        len(stamp) == 16 and ts[:16].replace("T", " ") == stamp.replace("T", " ")):
                    # Episodes record calls in order, without model-turn numbers: #1 is the first call.
                    if not sep or int(step) <= len(rec.get("tools") or []):
                        return True
        return False

    def _t_remember(self, fact: str, source: str = "", supersedes: str = "", until: str = "") -> str:
        at = clock.now()
        if UNTIL.search(fact.rstrip()):
            return "ERROR: give the last day as `until`, not at the end of the fact"
        if until:
            try:
                if parse_date(until) < at.date():
                    return f"ERROR: until {until!r} is before today ({at:%Y-%m-%d})"
            except ValueError:
                return f"ERROR: until {until!r} must be a valid YYYY-MM-DD date"
        if not isinstance(source, str) or not self._remember_source(source):
            return ("ERROR: source must be log:<episode ts>[#step], web:<url>, operator, "
                    "instance:<name> ([a-z0-9][a-z0-9_-]*), or inferred; "
                    "if you did not observe it in this run's tool results or your record, use source=inferred")
        facts = self.root / "memory" / "facts.md"
        old = self._fact_match(supersedes) if supersedes else ""
        stamp = f"{at:%Y-%m-%d %H:%M}"
        suffix = f" (supersedes: [{old.split(']')[0][3:]}])" if old else ""
        if until:
            suffix += f" (until: {until})"
        new = f"- [{stamp}] {fact.strip()}{suffix} (src: {source})"
        if old:
            self._retire_fact(old, f"superseded by [{stamp}]: {source}: {' '.join(fact.split())[:120]}", new)
        else:
            facts.parent.mkdir(parents=True, exist_ok=True)
            if not facts.exists():
                facts.write_text("# Facts I have learned\n\n")
            with facts.open("a+") as f:
                f.seek(0)
                text = f.read()
                if text and not text.endswith("\n"):
                    f.write("\n")
                f.write(new + "\n")
        retired = f"retired {old} (superseded by [{stamp}])" if old else ""
        over = active_size(facts.read_text(), at.date()) - FACTS_SHOWN_CHARS
        if over > 0:
            return (f"remembered\nActive facts are {over} characters over the {FACTS_SHOWN_CHARS} a prompt shows. "
                    "Lasting facts stay in view first. Use rewrite_facts in the next sleep to bring the size down."
                    + (f"\n{retired}" if retired else ""))
        return "remembered" + (f"; {retired}" if retired else "")

    def _fact_match(self, fact: str) -> str:
        path = self.root / "memory" / "facts.md"
        lines = [line for line in path.read_text().splitlines() if FACT_LINE.match(line)] if path.exists() else []
        key = fact.strip().removeprefix("- ").removeprefix("[").replace("]", "", 1)
        selector = re.fullmatch(r"(\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?)(?: (.+))?", key)
        matches = [line for line in lines if selector and line.startswith(f"- [{selector[1]}] ")
                   and line.split("] ", 1)[1].startswith(selector[2] or "")]
        if len(matches) != 1:
            candidates = matches or lines
            raise ValueError(f"fact {fact!r} matched {len(matches)} current facts; candidates: "
                             + ("; ".join(candidates) or "none"))
        return matches[0]

    def _retire_fact(self, old: str, evidence: str, new: str = "") -> str:
        path = self.root / "memory" / "facts.md"
        lines = path.read_text().splitlines()
        lines.remove(old)
        with (path.parent / "facts-archive.md").open("a") as f:
            f.write(f"\n## Retired (superseded) {clock.now():%Y-%m-%d %H:%M}\n\n{old} ({evidence})\n")
        if new:
            lines.append(new)
        path.write_text("\n".join(lines) + "\n")
        return f"retired {old} ({evidence})"

    def _t_retire_fact(self, fact: str, evidence: str) -> str:
        old = self._fact_match(fact)
        source = evidence.strip()
        at = old.split("]", 1)[0][3:]
        if source.startswith("log:") and self._remember_source(source):
            newer = datetime.fromisoformat(source[4:].partition("#")[0])
        elif source == "operator" or source.startswith("web:") and self._remember_source(source):
            newer = clock.now()
        else:
            try:
                observation = self._fact_match(source.removeprefix("fact:"))
                newer = datetime.fromisoformat(observation.split("]", 1)[0][3:])
            except ValueError:
                return "ERROR: evidence must cite a checked log:<episode ts>[#step], newer fact's date, web:<url>, or operator"
        if newer.astimezone().replace(tzinfo=None) <= datetime.fromisoformat(at):
            return f"ERROR: evidence {evidence!r} must be newer than [{at}]"
        return self._retire_fact(old, f"superseded by [{newer:%Y-%m-%d %H:%M}]: {source}")

    def _t_rewrite_facts(self, facts: str) -> str:
        lines = [l.strip() for l in facts.strip().splitlines() if l.strip()]
        bad = [l for l in lines if not FACT_LINE.match(l)]
        if not lines or bad:
            return (f"ERROR: write one fact per line as '- [YYYY-MM-DD HH:MM] fact' (keeping its date); "
                    f"not like that: {bad[0][:120]!r}" if bad else "ERROR: no facts given")
        # An observation source is attached only by remember, which checks it against my record: a consolidation may
        # keep or drop one, never invent one (Grok's review: rewrite_facts let any (src: web:…) through).
        known = set()
        for name in ("facts.md", "facts-archive.md"):
            path = self.root / "memory" / name
            known |= set(SOURCE.findall(path.read_text(errors="replace"))) if path.exists() else set()
        new = sorted({src for l in lines for src in SOURCE.findall(l)
                      if src.startswith(("web:", "log:")) and src not in known})
        if new:
            return (f"ERROR: {new[0]!r} is on no fact I hold: an observation source is added with remember, which "
                    f"checks it; a consolidation keeps the sources it merges (or says inferred)")
        text = "\n".join(lines)
        if len(text) > FACTS_MAX_CHARS:
            return f"ERROR: {len(text)} characters; consolidate to at most {FACTS_MAX_CHARS} (merge or drop more)"
        path = self.root / "memory" / "facts.md"
        if moved := self._moved_beside(path, "memory/facts.md"):
            return moved
        old = [l.strip() for l in path.read_text().splitlines() if l.strip().startswith("- ")] if path.exists() else []
        dropped = [l for l in old if l not in set(lines)]
        if dropped:
            with (self.root / "memory" / "facts-archive.md").open("a") as f:
                f.write(f"\n## Dropped in consolidation, {clock.now():%Y-%m-%d %H:%M}\n\n" + "\n".join(dropped) + "\n")
        path.write_text("# Facts I have learned\n\n" + text + "\n")
        return f"facts consolidated: {len(old)} -> {len(lines)} ({len(dropped)} archived in memory/facts-archive.md)"

    def _t_write_digest(self, text: str, quote: bool = False) -> str:
        text = text.strip()
        if not text:
            return "ERROR: empty digest"
        if len(text) > DIGEST_MAX_CHARS:
            return f"ERROR: {len(text)} characters; a digest is at most {DIGEST_MAX_CHARS}"
        with (self.root / "memory" / "digests.md").open("a") as f:
            f.write(f"\n## {clock.now():%Y-%m-%d %H:%M} — digest\n\n{text}\n")
        return "digest written"

    def _t_update_self_model(self, text: str, source: str = "", checked_with: str = "") -> str:
        # #139: only explicit operator attribution is gated; existing callers still work.
        if source == "operator":
            checked = checked_with.startswith("log:") and self._remember_source(checked_with)
            name, _, raw = checked_with.partition(":")
            if name in ("record", "history"):
                try:
                    args = json.loads(raw)
                    checked = any(e["tool"] == name and json.loads(e["args"]) == args
                                  and not e["result"].startswith("ERROR")
                                  and e["result"] != "(repeat: not run)" for e in self.log)
                except (ValueError, TypeError):
                    checked = False
            path = self.root / "self" / "self.md"
            held = set(path.read_text().splitlines()) if path.exists() else set()
            new = [line for line in text.splitlines() if line.strip() and not line.startswith("#") and line not in held]
            marked = all(re.search(r"operator's hypothesis, not verified \(\d{4}-\d{2}-\d{2}\)", line)
                         for line in new)
            if not checked and not marked:
                return "ERROR: operator claim needs checked_with from record/history or an episode, or a dated hypothesis marking"
        edit = selfedit.parse(f"<self_model>\n{text}\n</self_model>")
        if edit.new_self is None:
            return f"ERROR: self-model not changed: {edit.rejected or 'empty or no-change text'}"
        path = self.root / "self" / "self.md"
        if moved := self._moved_beside(path, "self/self.md"):
            return moved
        path.write_text(edit.new_self + "\n")
        return "self-model updated"

    def _t_commit_to(self, promise: str, due: str, criterion: str, made_to: str) -> str:
        from . import commitments   # an OSError here is a tool failure like any other: run() reports it
        return commitments.add(self.root, {"promise": promise, "due": due, "criterion": criterion, "made_to": made_to,
                                           "talk_id": self.commit_talk_id,
                                           **commitments.cycle_source(self.log, self.commit_inbox)},
                               self.commit_source, clock.now())

    def _t_update_personality(self, layer: str, text: str) -> str:
        return (self._moved_beside(self.root / "self" / "personality.md", "self/personality.md")
                or personality.update(self.root, layer, text))

    def _run_plugin(self, name: str, args: dict) -> str:
        # SHAFT_PYTHON: my own environment's interpreter (.venv/), set by the supervisor; I run on the system one.
        python = os.environ.get("SHAFT_PYTHON") or sys.executable
        proc = subprocess.run([python, "-E", "-s", "-m", "shaft.plugin_runner", name],
                              input=json.dumps(args), capture_output=True, text=True,
                              cwd=self.root, timeout=PLUGIN_TIMEOUT_S)
        if proc.returncode != 0:
            return f"ERROR: plugin {name} failed (exit {proc.returncode}): {proc.stderr[-1500:]}"
        return proc.stdout


def for_log(text: str) -> str:
    """Text for my tool log: whole up to LOG_CHARS, else cut there with a note saying so and how long it was."""
    return text if len(text) <= LOG_CHARS else text[:LOG_CHARS] + f"\n[... cut in the log, {len(text)} chars total]"


def _loggable(tool: str, raw_args: str) -> str:
    """The tool log goes into my episodes (and from there into my context): a key's value never does."""
    if tool != "secret_set":
        return raw_args
    try:
        args = json.loads(raw_args or "{}")
        return json.dumps({**args, "value": "[withheld]"} if isinstance(args, dict) else {}, ensure_ascii=False)
    except ValueError:
        return '{"value": "[withheld]"}'

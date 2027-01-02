"""Shared supervisor plumbing: paths, knobs, logging, git, instance lookup, commits."""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.parse
from datetime import datetime
from pathlib import Path

from .jsonl import jsonl_lines  # noqa: F401  (re-exported)

PROJECT = Path(__file__).resolve().parent.parent
# What a network call can raise when the far end is unreachable, resets, or stops mid-answer: http.client's
# IncompleteRead and RemoteDisconnected are HTTPExceptions, not OSErrors, so a retry on (URLError, OSError) let a
# reply cut short by OpenRouter escape — it crashed the broker's handler and wisp's sleep of 2026-10-15 04:34.
NETWORK_ERRORS = (urllib.error.URLError, OSError, http.client.HTTPException)
# The system interpreter, even when the supervisor itself runs inside a venv (the terminal client
# runs in .venv-ui): sandboxed agents cannot read a venv inside the home folder, and agents and
# launchd jobs must not depend on one.
PYTHON = str(getattr(sys, "_base_executable", None) or sys.executable)
INSTANCES = PROJECT / "instances"
# The Mac app's install keeps its own tools here: uv in bin/, the Python 3.12 that runs SHAFT in python/ (uv's
# UV_PYTHON_INSTALL_DIR), uv's cache in cache/. A Homebrew install has no such folder. Instances read bin/ and python/
# (sandbox._runtime_reads): their agent, plugins and tests run on that Python, and `run` uses that uv.


def _runtime_root() -> Path:
    """The .runtime folder that holds the interpreter running SHAFT, when the Mac app installed it; else PROJECT's.
    A gate's copy of the project (gate.committed_tree) has no .runtime of its own but runs on the install's Python:
    until 2026-11-26 its sandbox profiles then gave that Python no read rule, and every instance test and plugin check
    of an app install failed at interpreter start ("No module named 'encodings'")."""
    for parent in Path(PYTHON).absolute().parents:   # unresolved: a link never takes it out of the install
        if parent.name == "python" and parent.parent.name == ".runtime":
            return parent.parent
    return PROJECT / ".runtime"


RUNTIME = _runtime_root()
RUNTIME_READABLE = ("bin", "python")


class RuntimeLayoutError(RuntimeError):
    """core.RUNTIME is not laid out as the Mac app makes it: a link where a folder belongs. Nothing of it is used."""


def runtime_dir(name: str) -> Path | None:
    """core.RUNTIME/<name> (bin or python), resolved, when the app's install made it; None when there is none. Every
    profile reads it (sandbox._runtime_reads), so it must be what it says: a real folder directly inside a real runtime
    folder, never a link — `.runtime/python -> ~` would open the whole home, `.runtime/bin -> .runtime/cache` uv's
    cache. A symlinked `.runtime` itself is refused too (the app never makes one). Raises RuntimeLayoutError, naming
    the link, otherwise."""
    if name not in RUNTIME_READABLE:
        raise ValueError(f"{name!r} is not a runtime folder instances read ({', '.join(RUNTIME_READABLE)})")
    if RUNTIME.is_symlink():
        raise RuntimeLayoutError(f"{RUNTIME} is a link (to {os.path.realpath(RUNTIME)}), not the folder the Mac app "
                                 "makes: its runtime is not used")
    entry = RUNTIME / name
    if not entry.exists() and not entry.is_symlink():
        return None
    if entry.is_symlink() or not entry.is_dir():
        raise RuntimeLayoutError(f"{entry} is " + (f"a link (to {os.path.realpath(entry)})" if entry.is_symlink()
                                                   else "not a folder") + ", not the folder the Mac app makes: it is "
                                 "not used")
    real = entry.resolve()
    if real != RUNTIME.resolve() / name:
        raise RuntimeLayoutError(f"{entry} resolves to {real}, outside {RUNTIME.resolve()}: it is not used")
    return real
TEMPLATE = PROJECT / "template"
SUP_DIR = Path(os.environ.get("SHAFT_SUPERVISOR_DIR") or PROJECT / ".supervisor")  # tests point it elsewhere
HOME = Path.home()
# The Mac app reads a --json verb's errors as they are and shows them: there is no terminal to point at, so they name
# what to do in the app. A verb answering --json runs under app_wording(); say() picks the wording for its reader.
APP_MODE = False


def say(human: str, app: str) -> str:
    """The wording for whoever reads it: the terminal's, or (a --json verb, the Mac app) the app's."""
    return app if APP_MODE else human


@contextlib.contextmanager
def app_wording(on: bool = True):
    """Messages said inside it use the app's wording (say) when `on`: a --json verb's whole run."""
    global APP_MODE
    before, APP_MODE = APP_MODE, APP_MODE or bool(on)
    try:
        yield
    finally:
        APP_MODE = before
# The mind: what an instance remembers and writes for itself. Never in the project's git (which can be pushed):
# versioned in its private mind store (supervisor/mind.py).
MIND_PATHS = ("self", "memory", "notes", "inbox")
# The non-code state the instance's branch still holds: skills/ is a gene (evolution recombines it, the template
# ships one), not memory.
SKILL_PATHS = ("skills",)
# The supervisor's copy of SHAFT's own docs in each instance folder (runner.stage_docs), read-only to the instance:
# refreshed at every start from the project, so never staged on its branch (an exam's copy of the instance holds it
# as it is).
DOCS_COPY = "shaft-docs"
# The agent's memory-search vectors, a cache keyed by chunk hash (template shaft/memory.py INDEX and BINARY_INDEX):
# the JSON of an instance whose code predates the vector log, the log of one whose code has it. A copy of an
# instance (trial or exam) carries whichever exist, so it never embeds its whole mind again.
MEMORY_CACHES = (".tmp/memory-index.json", ".tmp/memory-index.bin")
DEFAULT_INSTANCE = "shaft"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")


# -- knobs: the supervisor's settings ---------------------------------------------------------
# Each is read once, when a process starts: from its environment, else the operator's settings file, else its default
# (env > file > default). The launchd services run with PATH alone in their environment, so for them the file is what
# sets a knob; `shaft settings` writes it (settings.py), the web UI's Settings page runs that verb.
SETTINGS_FILE = SUP_DIR / "settings.env"     # the operator's, gitignored (.supervisor/): KEY=value, value verbatim
SETTING_KEY = re.compile(r"^SHAFT_[A-Z0-9_]{1,60}$")
# Where a knob is read, for the operator: a long-running service holds the value it read at its start until it
# restarts; "runs" — cycles, sleeps, trials, batteries, write-ups, CLI commands — are fresh processes that read it
# when they start.
SERVICE_NAMES = ("api", "scheduler", "telegram", "web", "model", "embed", "listen")
KNOB_GROUPS = ("Judging", "Models and spend", "Codex", "Grok", "Claude", "Antigravity", "Trials", "Runs and conversations", "Inbox and benchmarks",
               "Local model", "Meetings", "Contacts", "Ports and paths")


@dataclasses.dataclass(frozen=True)
class Knob:
    name: str
    default: str
    parse: object                   # str -> value; ValueError (with the reason) for a value it cannot take
    help: str                       # one line: what it does
    group: str                      # a KNOB_GROUPS entry: where the Settings page shows it
    services: tuple                 # the long-running services that hold it (SERVICE_NAMES), plus "runs"
    web: bool                       # settable from the web UI; False: CLI only (ports, interpreters, endpoints)


KNOBS: dict[str, Knob] = {}         # every knob() call, in the order they were made
HELD: dict[str, dict] = {}          # what this process read for each knob: {"raw", "source"} (a service records it)
_on_knob = None                     # set by version.record_service: a knob read after start-up is recorded too
_file_cache: dict = {"stamp": None, "values": {}}


def settings_file() -> dict[str, str]:
    """The settings file's KEY=value lines (the value verbatim to the end of its line), read again when it changes."""
    try:
        st = SETTINGS_FILE.stat()
        stamp = (str(SETTINGS_FILE), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _file_cache["stamp"] != stamp:
        values = {}
        for line in SETTINGS_FILE.read_text().splitlines():
            key, eq, value = line.partition("=")
            if line.strip() and not line.lstrip().startswith("#") and eq and SETTING_KEY.match(key.strip()):
                values[key.strip()] = value
        _file_cache.update(stamp=stamp, values=values)
    return _file_cache["values"]


def resolve(k: Knob, env=None) -> tuple[object, str, str]:
    """(value, source, the raw text it was parsed from): env > settings file > default. A value its parser refuses
    is warned about and the next layer is used."""
    env = os.environ if env is None else env
    for source, raw in (("env", env.get(k.name)), ("file", settings_file().get(k.name))):
        if raw is None:
            continue
        try:
            return k.parse(raw), source, raw
        except (ValueError, TypeError) as e:
            where = "the environment" if source == "env" else SETTINGS_FILE
            print(f"warning: {k.name}={raw!r} in {where} is invalid ({e}); ignored", file=sys.stderr)
    return k.parse(k.default), "default", k.default


def knob(name: str, default: str, parse, help: str = "", *, group: str = "", services=("runs",), web: bool = True):
    """An operator setting: (value, source). Every call in the supervisor's code registers it with a one-line `help`,
    its Settings `group` and the `services` that hold it (test_settings checks each call does)."""
    k = KNOBS.get(name)
    if help or k is None:
        k = Knob(name, default, parse, help, group, tuple(services), web)
        if help:
            KNOBS[name] = k
    value, source, raw = resolve(k)
    HELD[name] = {"raw": raw, "source": source}
    if _on_knob:
        _on_knob()
    return value, source


# Parsers that refuse what the code using a knob could not run on: a bad value is refused when it is set, and an
# unusable one already in the environment or the file is warned about and skipped (resolve).
def positive_int(s: str) -> int:
    n = int(s)
    if n <= 0:
        raise ValueError(f"must be a whole number above 0, not {s!r}")
    return n


def on_off(s: str) -> bool:
    if s not in ("on", "off"):
        raise ValueError(f"must be on or off, not {s!r}")
    return s == "on"


def whole(s: str) -> int:
    n = int(s)
    if n < 0:
        raise ValueError(f"must be a whole number, 0 or more, not {s!r}")
    return n


def dollars(s: str) -> float:
    x = float(s)
    if not 0 <= x < float("inf"):
        raise ValueError(f"must be an amount in dollars, 0 or more, not {s!r}")
    return x


def hours(s: str) -> float:
    x = float(s)
    if not 0 <= x < float("inf"):
        raise ValueError(f"must be a number of hours, 0 or more, not {s!r}")
    return x


def port(s: str) -> int:
    n = int(s)
    if not 1 <= n <= 65535:
        raise ValueError(f"must be a port, 1–65535, not {s!r}")
    return n


def temperature(s: str) -> float:
    x = float(s)
    if not 0 <= x <= 2:
        raise ValueError(f"must be a temperature, 0–2, not {s!r}")
    return x


def gigabytes(s: str) -> float:
    x = float(s)
    if not 0 < x < 1024:
        raise ValueError(f"must be a number of gigabytes above 0, not {s!r}")
    return x


def ports(s: str) -> list[int]:
    return [port(p.strip()) for p in s.split(",")]


def model_name(s: str) -> str:
    s = s.strip()
    if not s or any(c.isspace() or c == "," for c in s):
        raise ValueError(f"must be one model name, e.g. claude-haiku-5-5 or openrouter/xiaomi/mimo-v2.6-pro, not {s!r}")
    return s


def model_names(s: str) -> list[str]:
    """A comma-separated list of model names (may be empty)."""
    return [model_name(m) for m in s.split(",") if m.strip()]


def custom_model(s: str) -> str:
    """A custom/<model> name, accepted only when SHAFT_CUSTOM_PRICES declares its price: an unpriced model would
    spend money the daily cap could not count."""
    from . import cloudllm
    if cloudllm.custom_price(s) is None:
        raise ValueError(f"{s!r} has no price: declare it in SHAFT_CUSTOM_PRICES as "
                         f"{{\"{s.removeprefix('custom/')}\": [input_usd_per_million, output_usd_per_million]}} "
                         f"(0 is allowed), so the daily cap can count it")
    return s


def cloud_model(s: str) -> str:
    """A model the supervisor calls itself: Claude (claude-…) on Anthropic's API, openrouter/…, or a priced custom/…."""
    s = model_name(s)
    if s.startswith("custom/"):
        return custom_model(s)
    if not (s.startswith("claude-") or s.startswith("openrouter/")):
        raise ValueError(f"must be a claude-… or openrouter/… or custom/… model, not {s!r}")
    return s


def instance_model(s: str) -> str:
    """A cloud or registered plan model an instance or bake-off may run on."""
    from . import planchannel
    s = model_name(s)
    if s.startswith("custom/"):
        return custom_model(s)
    if not (s.startswith("claude-") or s.startswith("openrouter/") or planchannel.serves(s)):
        plans = " or ".join(f"{p}/…" for p in planchannel.PROVIDERS)
        raise ValueError(f"must be a claude-… or openrouter/… or custom/… or {plans} model, not {s!r}")
    return s


def any_model(s: str) -> str:
    """A model the supervisor can call for itself (modelcall: judges, recaps, describe_image): claude-…, openrouter/…,
    a priced custom/… or a codex/… model, checked against the cached list and SHAFT_CODEX_MODELS when available."""
    s = model_name(s)
    if s.startswith("codex/"):
        from . import codexcli
        listed = codexcli.models(refresh=False)
        if (codexcli.MODELS and s not in codexcli.MODELS) or (listed and s not in listed):
            raise ValueError(f"{s!r} is not listed by Codex with SHAFT_CODEX_MODELS ({', '.join(listed)})")
        return s
    if s.startswith("custom/"):
        return custom_model(s)
    if not (s.startswith("claude-") or s.startswith("openrouter/")):
        raise ValueError(f"must be a claude-…, openrouter/…, priced custom/… or codex/… model, not {s!r}")
    return s


NO_FALLBACK = "none"


def fallback_model(s: str) -> str:
    """A fallback model (any_model), or `none`: no fallback — what would have fallen back ends with its own error, and
    nothing is moved onto a model the operator has no provider for."""
    s = model_name(s)
    return s if s == NO_FALLBACK else any_model(s)


def channel_fallback(s: str) -> str:
    """What a live run uses after its plan channel (codex/, grok/) fails: a model the broker calls directly —
    claude-…, openrouter/… or a priced custom/… — or `none` (the channel's failure ends the run)."""
    s = model_name(s)
    if s.partition("/")[0] in ("codex", "grok"):
        raise ValueError(f"{s!r} is a plan model: a failed plan channel falls back to a claude-…, openrouter/… or "
                         f"priced custom/… model, or none")
    return s if s == NO_FALLBACK else cloud_model(s)


def any_models(s: str) -> list[str]:
    """A non-empty comma-separated list of any_model names."""
    out = [any_model(m) for m in s.split(",") if m.strip()]
    if not out:
        raise ValueError("must name at least one model")
    return out


def claude_model(s: str) -> str:
    """A Claude model, called on Anthropic's API."""
    s = model_name(s)
    if not s.startswith("claude-"):
        raise ValueError(f"must be a Claude model (claude-…): it is called on Anthropic's API, not {s!r}")
    return s


def openrouter_model(s: str) -> str:
    s = model_name(s)
    if not s.startswith("openrouter/"):
        raise ValueError(f"must be an openrouter/… model: it is called on OpenRouter, not {s!r}")
    return s


def cloud_models(s: str) -> list[str]:
    """A non-empty comma-separated list of cloud_model names."""
    out = [cloud_model(m) for m in s.split(",") if m.strip()]
    if not out:
        raise ValueError("must name at least one model")
    return out


def http_url(s: str) -> str:
    """An http(s) URL with a host (or empty: not set)."""
    from urllib.parse import urlsplit
    s = s.strip()
    if s and not ((u := urlsplit(s)).scheme in ("http", "https") and u.netloc):
        raise ValueError(f"must be an http:// or https:// URL, not {s!r}")
    return s


def custom_prices(s: str) -> dict:
    """{"<model>": [input_usd_per_million, output_usd_per_million]}: non-negative numbers, 0 allowed."""
    v = json_object(s)
    for model, p in v.items():
        ok = (isinstance(p, list) and len(p) == 2
              and all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < float("inf") for x in p))
        if not ok:
            raise ValueError(f"the price of {model!r} must be [input_usd_per_million, output_usd_per_million], "
                             f"two non-negative numbers, not {p!r}")
    return {m: (float(p[0]), float(p[1])) for m, p in v.items()}


def json_object(s: str) -> dict:
    v = json.loads(s)
    if not isinstance(v, dict):
        raise ValueError(f"must be a JSON object ({{…}}), not {type(v).__name__}")
    return v


CYCLE_TIMEOUT_S, CYCLE_SRC = knob(
    "SHAFT_CYCLE_TIMEOUT_S", "2400", positive_int, "seconds a cycle (and a trial's replayed cycle) may run before it "
    "is stopped", group="Runs and conversations")
SLEEP_TIMEOUT_S, SLEEP_SRC = knob(
    "SHAFT_SLEEP_TIMEOUT_S", "5400", positive_int, "seconds the nightly sleep (consolidation) may run; nobody is "
    "waiting for it", group="Runs and conversations")
PAUSE_ALERT_HOURS, _ = knob(
    "SHAFT_PAUSE_ALERT_HOURS", "3", whole, "hours an operator pause may last before an alert; 0 = off",
    group="Runs and conversations", services=("runs", "web"))
# 8780: SHAFT's own Bonsai 2 server (supervisor/bonsai_server.py); Atomic Chat's 1337 is no longer used.
LLM_PORTS, PORTS_SRC = knob(
    "SHAFT_LLM_PORTS", "8780", ports, "the local model servers' ports a run's sandbox may reach (the first is SHAFT's "
    "own server)", group="Ports and paths", services=("runs", "api", "web"), web=False)
CORE_MIN_HOURS, CORE_SRC = knob(
    "SHAFT_CORE_MIN_HOURS", "72", whole, "hours an instance's core personality must stay unchanged before it may "
    "change it again", group="Runs and conversations", services=("runs", "api"))
EMBED_PORT, EMBED_SRC = knob(   # SHAFT's embedding service (memory search)
    "SHAFT_EMBED_PORT", "8782", port, "the embedding service's port (memory search), which every run may reach",
    group="Ports and paths", services=("runs", "api", "web"), web=False)
BROKER_MAX_CALLS, BROKER_SRC = knob(
    "SHAFT_BROKER_MAX_CALLS", "60", positive_int, "supervisor tool calls (broker) one run may make",
    group="Runs and conversations", services=("runs", "api"))
# A conversation (terminal or API) quiet this long is closed and written up into the journal.
IDLE_MINUTES, IDLE_SRC = knob(
    "SHAFT_IDLE_MINUTES", "30", positive_int, "minutes a conversation (terminal, web, Telegram, API) may stay quiet "
    "before it is closed and written up into the journal", group="Runs and conversations",
    services=("runs", "api", "telegram"))
WAITING_QUESTION_DAYS, WAITING_QUESTION_SRC = knob(
    "SHAFT_WAITING_QUESTION_DAYS", "7", positive_int, "days an unanswered question stays in Waiting for you before "
    "leaving the list on its own", group="Runs and conversations", services=("web",))
UNANSWERED = "I stopped before I could answer: "      # how a reply that ran out of steps begins (api.no_answer)
API_TALKS = SUP_DIR / "api_talks.json"
RESTARTING_SAID = "the server is restarting, try again in a moment"


class Restarting(Exception):
    """A conversation or reply refused while `shaft deploy` restarts the services conversations run through."""


def _restart_barrier_file():
    SUP_DIR.mkdir(parents=True, exist_ok=True)
    return open(SUP_DIR / "restarting.lock", "a")


@contextlib.contextmanager
def admitting():
    """Held (shared) while a conversation opens, an API message touches it, or an API reply registers. While a
    restart holds restart_barrier, admission raises Restarting instead of waiting, so no reply can register
    between the restart's checks and the replacement of the services."""
    with _restart_barrier_file() as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Restarting(RESTARTING_SAID) from None
        yield


@contextlib.contextmanager
def restart_barrier(wait_s: float = 10):
    """Held (exclusive) from a restart's checks until the services it restarts are replaced: no conversation or API
    reply registers in between (admitting). Admission holds its share for a moment only, so
    the barrier is taken within `wait_s` or the deploy says so."""
    import time
    with _restart_barrier_file() as f:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"conversations kept registering for {wait_s:.0f} s: the services were not "
                                       f"restarted") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
# What the unsandboxed supervisor reads out of an instance's folder, which the instance fills as it likes: one file, and
# one walk of a folder tree (the gate's code snapshot, read into memory; a battery exam's copy, written to disk). Past
# a bound the read fails, explicitly — never an empty or partial answer (the gate then fails closed) — rather than
# taking the Mac's memory, disk or file descriptors (Codex review of 151088d, 2026-10-24).
FILE_READ_MAX_MB, _ = knob(
    "SHAFT_FILE_READ_MAX_MB", "512", positive_int, "megabytes the supervisor reads from one file in an instance's "
    "folder (a bigger one is refused)", group="Runs and conversations",
    services=("runs", "api", "web", "scheduler", "telegram"))
SNAPSHOT_MAX_MB, _ = knob(
    "SHAFT_SNAPSHOT_MAX_MB", "512", positive_int, "megabytes of an instance's code the gate reads to check a change "
    "(more, and the change is not kept)", group="Runs and conversations", services=("runs", "api"))
COPY_MAX_GB, _ = knob(
    "SHAFT_COPY_MAX_GB", "8", gigabytes, "gigabytes the supervisor copies of an instance's folder for a battery exam "
    "or a gate's scratch copy (more, and the exam or the check fails)", group="Runs and conversations",
    services=("runs", "api", "scheduler"))
TREE_MAX_FILES, _ = knob(
    "SHAFT_TREE_MAX_FILES", "200000", positive_int, "files and folders the supervisor reads or copies in one walk of "
    "an instance's folder (the gate's code snapshot, a battery exam's copy)", group="Runs and conversations",
    services=("runs", "api"))
TREE_MAX_DEPTH, _ = knob(
    "SHAFT_TREE_MAX_DEPTH", "64", positive_int, "folders deep the supervisor walks in an instance's folder (the gate's "
    "code snapshot, a battery exam's copy)", group="Runs and conversations", services=("runs", "api"))


def describe_knobs() -> str:
    return (f"cycle_timeout_s={CYCLE_TIMEOUT_S} [{CYCLE_SRC}] sleep_timeout_s={SLEEP_TIMEOUT_S} [{SLEEP_SRC}] llm_ports={LLM_PORTS} [{PORTS_SRC}] "
            f"core_min_hours={CORE_MIN_HOURS} [{CORE_SRC}] broker_max_calls={BROKER_MAX_CALLS} [{BROKER_SRC}] "
            f"idle_minutes={IDLE_MINUTES} [{IDLE_SRC}] "
            f"python={PYTHON}")


_PHASES = __import__("threading").local()   # the phases being timed on this thread (timed_phases), or none
SLOW_PHASES_S = 5.0                          # a step at least this long logs where its time went


@contextlib.contextmanager
def timed_phase(label: str):
    """Time one phase of the step timed_phases is timing on this thread; nothing when none is."""
    import time
    t0 = time.monotonic()
    try:
        yield
    finally:
        rec = getattr(_PHASES, "rec", None)
        if rec is not None:
            rec.append((label, time.monotonic() - t0))


@contextlib.contextmanager
def timed_phases(what: str):
    """Time a step and, when it took SLOW_PHASES_S or more, log its phases ('ember: settling the paused live took
    521s: ledger copy 503s, mind commit 9s, …'): a settle once held an operator's reply for nine minutes and nothing
    said where (2026-12-14). Phases nest; each is listed once, longest first."""
    import time
    outer, _PHASES.rec = getattr(_PHASES, "rec", None), []
    t0 = time.monotonic()
    try:
        yield
    finally:
        rec, _PHASES.rec = _PHASES.rec, outer
        took = time.monotonic() - t0
        if outer is not None:
            outer.extend(rec)
        if took >= SLOW_PHASES_S:
            parts = ", ".join(f"{label} {s:.0f}s" for label, s in sorted(rec, key=lambda p: -p[1]) if s >= 0.5)
            try:
                log(f"{what} took {took:.0f}s: {parts or 'no phase over half a second'}")
            except OSError:
                pass


MIND_LOCK_WAIT_S = 30.0


_mind_mine = threading.local()       # .held: this thread has an instance's mind write lock


@contextlib.contextmanager
def mind_writes(root: Path):
    """The instance's mind write lock (its agent's state.mind_lock: .tmp/mind-writes.lock), held while the mind is
    committed: replies of the instance run at once, and a commit beside an episode being appended stored half a line.
    Taken through the folder's descriptor, never through a link; a missing or linked .tmp holds nothing. Within itself
    it is held already."""
    if getattr(_mind_mine, "held", None) == str(root):
        yield
        return
    try:
        fd_dir = dir_beneath(root, [".tmp"])
    except (FileNotFoundError, UnsafePath, OSError):
        yield
        return
    try:
        fd = os.open("mind-writes.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=fd_dir)
    except OSError:
        os.close(fd_dir)
        yield
        return
    os.close(fd_dir)
    import time
    try:
        give_up = time.monotonic() + MIND_LOCK_WAIT_S   # the instance holds it too: never wait on it forever
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= give_up:
                    log(f"{root.name}: its mind write lock was held for {MIND_LOCK_WAIT_S:.0f}s: committed without it")
                    break
                time.sleep(0.05)
        _mind_mine.held = str(root)
        yield
    finally:
        _mind_mine.held = None
        os.close(fd)


def log(msg: str) -> None:
    SUP_DIR.mkdir(exist_ok=True)
    with (SUP_DIR / "supervisor.log").open("a") as f:
        f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")


def secrets_env() -> dict[str, str]:
    """Supervisor-only secrets from PROJECT/.env (never passed to instances)."""
    out: dict[str, str] = {}
    path = PROJECT / ".env"
    for line in path.read_text().splitlines() if path.exists() else []:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"\'')
    return out


SECRET_NAMES_RE = re.compile(r"^(ANTHROPIC_API_KEY|OPENROUTER_API_KEY|SCRAPEBADGER_API_KEY|SHAFT_CUSTOM_API_KEY|"
                             r"CLAUDE_CODE_OAUTH_TOKEN|HF_TOKEN|SHAFT_API_KEY|SHAFT_INBOX_KEY|SHAFT_API_LOGINS|"
                             r"TELEGRAM_TOKEN_[A-Z0-9_]+|"
                             r"GMAIL_[A-Z0-9_]+_CLIENT_(ID|SECRET))$")


def set_secret_env(name: str, value: str | None) -> None:
    """The one writer of PROJECT/.env: set NAME=value (None removes it). Atomic (temp file + os.replace), serialised by
    SUP_DIR/env.lock, mode 0600. A key keeps its line; a new one goes last; every other line is kept byte for byte."""
    set_secret_env_many({name: value})


def set_secret_env_many(values: dict[str, str | None]) -> None:
    """Save related secret keys together in one replacement."""
    for name, value in values.items():
        if not SECRET_NAMES_RE.fullmatch(name):
            raise ValueError(f"{name!r} is not a secret name the supervisor stores")
        if value is not None and ("\n" in value or "\r" in value or "\0" in value):
            raise ValueError(f"the value for {name} must be a single line")
    path = PROJECT / ".env"
    SUP_DIR.mkdir(exist_ok=True)
    with (SUP_DIR / "env.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = path.read_bytes().decode("utf-8").splitlines(keepends=True) if path.exists() else []
        pending = dict(values)
        out: list[str] = []
        for line in old:
            text = line.strip()                                          # the reader's parse (secrets_env)
            name = text.split("=", 1)[0].strip() if "=" in text and not text.startswith("#") else None
            if name in values:
                value = pending.pop(name, None)
                if value is not None:
                    out.append(f"{name}={value}\n")
            else:
                out.append(line)
        for name, value in pending.items():
            if value is None:
                continue
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append(f"{name}={value}\n")
        fd, tmp = tempfile.mkstemp(prefix=".env.", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write("".join(out).encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(PROJECT), *args], capture_output=True, text=True, check=check)


def git_wt(root: Path, *args: str, check: bool = True, project: Path | None = None,
           input: str | bytes | None = None, text: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run git in an instance worktree without trusting anything inside it.

    The worktree's `.git` file is writable by the instance, which could point it at
    a fake repository whose config runs commands (hooks, fsmonitor). So the git dir
    is taken from the main repository's own worktree registry, and hooks are off.
    """
    admin = _worktree_admin_dir(root, project or PROJECT)
    return subprocess.run(
        ["git", f"--git-dir={admin}", f"--work-tree={root}", "-c", "core.hooksPath=/dev/null",
         "-c", "core.fsmonitor=false", *args],
        cwd=root, capture_output=True, text=text, check=check, input=input,
        env={**os.environ, **env} if env else None)


def _git_common_dir(project: Path) -> Path:
    """The project's own git directory: .git, or — when the supervisor's checkout is itself a linked worktree (a branch
    being worked on) — the main repository's, which its .git file names. Read from the supervisor's checkout, never
    from an instance's."""
    dot = project / ".git"
    if not dot.is_file():
        return dot
    gitdir = Path(dot.read_text().strip().removeprefix("gitdir:").strip())
    gitdir = gitdir if gitdir.is_absolute() else (project / gitdir).resolve()
    common = gitdir / "commondir"
    return (gitdir / common.read_text().strip()).resolve() if common.is_file() else gitdir


def _worktree_admin_dir(root: Path, project: Path) -> Path:
    for admin in (_git_common_dir(project) / "worktrees").glob("*"):
        gitdir = admin / "gitdir"
        if gitdir.exists() and Path(gitdir.read_text().strip()).resolve() == (root / ".git").resolve():
            return admin
    raise SystemExit(f"{root} is not a registered worktree of {project} (try: shaft setup)")


def instance_root(name: str) -> Path:
    root = INSTANCES / name
    if not (root / "shaft").is_dir() or not (root / ".git").exists():
        known = ", ".join(instance_names()) or "none"
        raise SystemExit(f"no instance named {name!r} (instances: {known})")
    return root


def instance_names() -> list[str]:
    return sorted(p.name for p in INSTANCES.iterdir() if (p / "shaft").is_dir()) if INSTANCES.exists() else []


def paused(name: str) -> bool:
    return (SUP_DIR / "paused").exists() or (SUP_DIR / f"paused-{name}").exists()


def paused_alone(name: str) -> bool:
    """Only the individual flag hides a sidebar row; pause-all must keep rows visible."""
    return (SUP_DIR / f"paused-{name}").exists()


def long_pauses(now: datetime | None = None) -> list[dict]:
    """Operator flags past the alert threshold (2026-10-28, A1): a forgotten
    operator pause has no expiry. Old or damaged flag contents fall back to their file's modification time."""
    if not PAUSE_ALERT_HOURS:
        return []
    now = now or datetime.now()
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    out = []
    for flag in sorted(SUP_DIR.glob("paused*")):
        if flag.name != "paused" and not flag.name.startswith("paused-"):
            continue
        try:
            try:
                since = datetime.fromisoformat(flag.read_text().strip())
            except (ValueError, UnicodeError):
                since = datetime.fromtimestamp(flag.stat().st_mtime)
            if since.tzinfo is not None:
                since = since.astimezone().replace(tzinfo=None)
        except OSError:                          # resumed while this snapshot was read
            continue
        hours = (now - since).total_seconds() / 3600
        if hours >= PAUSE_ALERT_HOURS:
            out.append({"name": "all" if flag.name == "paused" else flag.name[7:],
                        "since": since, "hours": hours})
    return out


def write_first_reply(name: str, then: str, created: str | None = None) -> None:
    """`.supervisor/first-reply-<name>`: what to do once the operator has answered the welcome (atomic, 0600)."""
    SUP_DIR.mkdir(exist_ok=True)
    path = SUP_DIR / f"first-reply-{name}"
    fd, tmp = tempfile.mkstemp(prefix=f".first-reply-{name}.", dir=SUP_DIR)     # exclusive, 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"then": then,
                                "created": created or datetime.now().astimezone().isoformat(timespec="seconds")}))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _pause_outlives_first_reply(name: str | None):
    """While a named pause is set: a marker saying "resume" now says "stay", under the marker's lock, held until the
    flag is written, so an automatic resume already under way ends first. Only when there is a marker. Never fails a
    pause."""
    with contextlib.ExitStack() as held:
        try:
            if name and (marker := SUP_DIR / f"first-reply-{name}").exists():
                held.enter_context(first_reply_lock(name))
                with contextlib.suppress(FileNotFoundError):        # the first reply took it while this waited
                    data = json.loads(marker.read_text())
                    if isinstance(data, dict) and data.get("then") == "resume":
                        created = data.get("created")
                        write_first_reply(name, "stay", created if isinstance(created, str) else None)
        except (OSError, ValueError) as e:
            with contextlib.suppress(OSError):
                log(f"{name}: its first-reply marker could not be set to stay, so the first reply may end this pause: "
                    f"{type(e).__name__}: {e}")
        yield


def set_paused(name: str | None, enabled: bool, *, reason: str = "the operator", write_flag: bool = True,
               note: bool = True) -> None:
    """Set or lift a pause flag (`.supervisor/paused-<name>`, or `paused` for all), then tell each instance it touches
    in a journal note: the scheduler leaves a paused instance out without a word, and tundra took an operator pause
    (2026-10-25 12:42 to 26 14:36) for the scheduler silently skipping its wakes. Re-pausing writes nothing here,
    but on an instance still waiting for its first reply it keeps that reply from resuming it. Notes are best effort
    and never stop the pause, resume, kill or delete that called this. `write_flag=False` (pausing only) writes just
    the note for a flag already in place, `note=False` just the flag: `shaft new` pauses before the worktree exists, so
    no scheduler tick can wake it, and notes once it does."""
    flag = SUP_DIR / (f"paused-{name}" if name else "paused")
    now = datetime.now()
    SUP_DIR.mkdir(exist_ok=True)
    if enabled:
        if write_flag:
            with _pause_outlives_first_reply(name):
                try:
                    with flag.open("x") as f:
                        f.write(now.isoformat())
                except FileExistsError:
                    return
        else:
            try:
                now = datetime.fromisoformat(flag.read_text().strip())
            except (OSError, UnicodeError, ValueError):
                pass
        if not note:
            return
        title = f"Supervisor: paused by {reason}"
        body = f"{'Global pause' if name is None else 'Pause'} started at {now:%Y-%m-%d %H:%M} by {reason}. "
        body += "No autonomous cycle, nightly sleep, job or battery starts while paused. Conversations still run."
    else:
        try:
            started = datetime.fromisoformat(flag.read_text().strip())
            if started.tzinfo is not None:      # a stamp written with its zone: as local time
                started = started.astimezone().replace(tzinfo=None)
            minutes = max(0, round((now - started).total_seconds() / 60))
            duration = (f"The pause lasted {minutes // 60} h {minutes % 60} min (since {started:%Y-%m-%d %H:%M})."
                        if minutes >= 60 else f"The pause lasted {minutes} min (since {started:%Y-%m-%d %H:%M}).")
        except (OSError, UnicodeError, ValueError):
            duration = "The pause duration is unknown because its stored start time could not be read."
        try:
            flag.unlink()
        except FileNotFoundError:
            return
        title = f"Supervisor: resumed by {reason}"
        body = f"{'Global pause' if name is None else 'Pause'} ended at {now:%Y-%m-%d %H:%M}. {duration}"
    for affected in ([name] if name else instance_names()):
        try:
            root = INSTANCES / affected
            if not root.is_dir():       # delete also clears the flag after removing the instance
                continue
            note = body
            if not enabled:
                if name is None and (SUP_DIR / f"paused-{affected}").exists():
                    note += " The global pause ended, but this instance is still individually paused."
                elif paused(affected):
                    note += " This instance is still paused by the global pause."
                else:
                    note += " Autonomous starts are allowed again."
            journal_note(root, title, note)
        except Exception as e:
            log(f"{affected}: journal note {title!r} NOT written: {e}")


def update_queued(name: str) -> str | None:
    """When a `shaft update` that found the instance busy was queued, else None. The scheduler runs it once the
    instance is idle and quiet, before any wake (autonomy.update_jobs)."""
    try:
        return (SUP_DIR / f"update-queued-{name}").read_text().strip() or "?"
    except OSError:
        return None


def set_update_queued(name: str, on: bool) -> None:
    flag = SUP_DIR / f"update-queued-{name}"
    if not on:
        flag.unlink(missing_ok=True)
    elif not flag.exists():   # the first request's time: a retry does not move it
        SUP_DIR.mkdir(exist_ok=True)
        flag.write_text(datetime.now().isoformat(timespec="milliseconds"))   # it also names the request (update_ended)


def instance_config(name: str) -> dict[str, str]:
    """An instance's config.env (KEY="value"  # comment), read as text — never executed, never through a link."""
    try:
        return config_values(safe_read(instance_root(name), "config.env"))
    except (OSError, UnsafePath, ValueError):
        return {}


CONFIG_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def config_set_line(key: str, value, comment: str = "") -> str:
    """The config.env line that sets `key` to `value`, as both writers write it (the instance's set_config and the
    operator's `shaft config`), or ValueError: a line that would not read back as exactly this one value."""
    key, value = str(key).strip(), str(value)
    if not CONFIG_KEY.match(key):
        raise ValueError(f"{key!r}: a key is an UPPER_CASE name, e.g. WAKE_INTERVAL_MINUTES")
    if len(value) > 500 or any(c in value for c in '"\n\r\0'):
        raise ValueError("a value is one line of at most 500 characters, without double quotes")
    if any(c in comment for c in "\n\r\0"):
        raise ValueError("a comment is one line")
    return f'{key}="{value}"' + (f"   # {comment}" if comment else "")


@contextlib.contextmanager
def config_lock(path: Path):
    """One writer of a config.env at a time, across processes: the broker's set_config, the gate undoing it and the
    operator's `shaft config` each read the file, change one line and write it back. Without the lock an operator
    write landing between set_config's read and write was lost."""
    import fcntl
    locks = SUP_DIR / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(Path(path).resolve()).encode()).hexdigest()[:16]
    with (locks / f"config-{digest}.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _config_key(line: str) -> str | None:
    key, eq, _ = line.partition("=")
    return key.strip() if eq and key.strip().isidentifier() else None


def config_values(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if key := _config_key(line):
            value = line.partition("=")[2].strip()
            out[key] = value[1:].split('"')[0] if value.startswith('"') else value.split("#")[0].strip()
    return out


def config_line(text: str, key: str) -> str | None:
    """The line that sets `key` in config.env text (the last one: it is the one that counts), or None."""
    found = [line for line in text.splitlines() if _config_key(line) == key]
    return found[-1] if found else None


def config_with(text: str, key: str, line: str | None) -> str:
    """config.env text with the line that sets `key` replaced by `line` — appended if no line sets it,
    removed if `line` is None. An appended line comes after one blank line: it starts a run of its own, so it never
    shares the comment of the keys above it (opconfig._comments). Removing the last line also removes one blank line
    directly above it, so an append followed by its undo gives back the same bytes. Every other line stays as it is."""
    lines = text.splitlines()
    at = max((i for i, l in enumerate(lines) if _config_key(l) == key), default=None)
    if at is None:
        if line is not None:
            if lines:                               # always, so removing it again (an undo) is exact
                lines.append("")
            lines.append(line)
    elif line is None:
        if at == len(lines) - 1 and at > 0 and not lines[at - 1].strip():
            del lines[at - 1:]
        else:
            del lines[at]
    else:
        lines[at] = line
    return "\n".join(lines) + "\n" if lines else ""


def _tool_settings(name: str) -> dict:
    """What the operator set for this instance (`shaft tools`, `shaft share`), in the supervisor's
    folder — never in the instance's config.env, which the instance can change (set_config): it must not widen
    its own access."""
    try:
        return _read_tool_settings(name)
    except ToolSettingsError:
        return {}


class ToolSettingsError(ValueError):
    """The operator's tool settings cannot be read."""


def _read_tool_settings(name: str) -> dict:
    path = SUP_DIR / "tools" / f"{name}.json"
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        if not path.is_symlink():
            return {}
        raise ToolSettingsError(f"the operator's tool settings cannot be read ({path}: missing link target)") from None
    except (OSError, ValueError, RecursionError) as e:
        reason = f"{path}: {type(e).__name__}: {e}"
        raise ToolSettingsError(f"the operator's tool settings cannot be read ({reason})") from None
    if not isinstance(data, dict):
        raise ToolSettingsError(f"the operator's tool settings cannot be read ({path}: expected a JSON object)")
    return data


class StaleSetting(ValueError):
    """The operator's setting changed since it was read."""


def limit_value(limit: str, value: str):
    """Parse the operator's CLI or app limit using the same validation."""
    import math
    if value == "off":
        return None
    try:
        new = round(float(value), 2)
        if math.isfinite(new) and new > 0:
            return new
    except (ValueError, OverflowError):
        pass
    raise ValueError(f"{limit} must be a positive amount (or off), not {value!r}")


def _update_tool_settings(name: str, *, expect: dict | None = None, **changes) -> None:
    """Compare and update owned keys without losing another operator writer's changes."""
    def change(data: dict) -> None:
        if expect is not None and any(data.get(k) != v for k, v in expect.items()):
            raise StaleSetting(f"{name}'s tool settings changed")
        data.update(changes)
    _modify_tool_settings(name, change)


GRANT_ROWS = ("archive", "mail", "mail_watch", "gdrive", "gdocs", "apple_reminders", "gchat", "meetings", "shortcuts",
              "messenger", "calendar", "ssh")


def _check_replaced(path: Path, was: dict, now: dict) -> None:
    """A grant is changed from what was understood of it: one that was not understood would be lost."""
    for key, old in was.items():
        if old is None or now.get(key) == old or key == "printing" and old is True:     # True: before printers had names
            continue
        wrong = ""
        if key in GRANT_ROWS:
            wrong = "" if isinstance(old, list) and all(isinstance(r, dict) for r in old) else "a list of objects"
        elif key == "printing":
            wrong = "" if isinstance(old, list) and all(isinstance(r, str) for r in old) else "a list of names"
        elif key == "shared":
            wrong = "" if isinstance(old, str) or isinstance(old, list) and all(isinstance(r, (str, dict)) for r in old) \
                else "a list of folders"
        elif key in ("browser_tabs", "screen"):
            never = old.get("never", []) if isinstance(old, dict) else None
            wrong = "" if isinstance(never, list) and all(isinstance(v, str) for v in never) else "an object"
        if wrong:
            raise ToolSettingsError(f"the operator's tool settings cannot be read ({path}: {key} must be {wrong})")


def _modify_tool_settings(name: str, change) -> None:
    """Read, change in place (`change(data)`) and write this instance's tool settings under one lock: a change computed
    from what another writer is replacing meanwhile can never land (the read and the write are one step)."""
    import tempfile
    path = SUP_DIR / "tools" / f"{name}.json"
    with config_lock(path):
        data = _read_tool_settings(name)
        _tools_off(name, data)
        was = dict(data)
        change(data)
        _check_replaced(path, was, data)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}-")
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump({k: v for k, v in data.items() if v is not None}, stream, indent=1)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)


def _set_grant_rows(name, setting, rows, was, named, read, *fields, before_write=None):
    """Store `rows`. With `was` (`read(name)` as the caller had it), only what the caller changed is applied to what is
    stored by now: a row it took away goes, one it put or changed goes in, any other stays as stored. A row it put or
    changed, or grants again as it was (`named`), must still be as the caller read it: otherwise nothing is stored, or
    a send right or write access taken away in those seconds would come back, or a grant that is off be reported on."""
    def key(row):
        if not fields:
            return row if isinstance(row, str) else None
        if isinstance(row, dict) and all(f in row and (row[f] is None or isinstance(row[f], str)) for f in fields):
            return tuple(row[f] for f in fields)
        return None

    def by_key(some):
        found = {}
        for row in some:
            found.setdefault(key(row), row)
        return found

    def change(data):
        nonlocal rows
        if was is not None:
            old, new, now = by_key(was), by_key(rows), by_key(read(name))     # read under the lock: what `data` holds
            put = {k: row for k, row in new.items() if row != old.get(k) or named is not None and k == key(named)}
            if any(now.get(k) not in (old.get(k), row) for k, row in put.items()):
                raise StaleSetting(f"{name}'s access changed meanwhile. Nothing was changed: try again.")
            put = {k: row for k, row in put.items() if now.get(k) != row}
            drop = (old.keys() - new.keys()) | put.keys()
            current = data.get(setting)
            rows = ([row for row in (current if isinstance(current, list) else []) if key(row) not in drop]
                    + list(put.values()))
        if before_write is not None:
            before_write(rows)
        data[setting] = rows or None

    _modify_tool_settings(name, change)
    return rows


def tool_access(name: str) -> tuple[set[str], dict[str, Path], set[str]]:
    """(tools switched off, shared folders, the labels of those it may also change), read once and together for a process
    that keeps them while it runs. A file that is there and cannot be read raises: `_tool_settings` reads it as empty,
    which is every tool switched on."""
    data = _read_tool_settings(name)
    entries = _shared_entries(data.get("shared"))
    return (_tools_off(name, data), {e["label"]: Path(e["path"]) for e in entries},
            {e["label"] for e in entries if e.get("write")})


def _tools_off(name: str, data: dict) -> set[str]:
    off = data.get("off")
    if off is None:
        return set()
    if not isinstance(off, list) or not all(isinstance(tool, str) for tool in off):
        raise ToolSettingsError(f"the operator's tool settings cannot be read ({SUP_DIR / 'tools' / f'{name}.json'}: "
                                "off must be a list of strings)")
    return set(off)


def disabled_tools(name: str) -> set[str]:
    """Supervisor tools the operator switched off for this instance (`shaft tools <name> off <tool>`): an
    instance must not switch a tool that costs the operator money (delegate_coding) back on for itself."""
    off = _tool_settings(name).get("off")
    return {tool for tool in off if isinstance(tool, str)} if isinstance(off, list) else set()


# -- the operator's folders an instance may read ---------------------------------------------------------------
# shaft asked for "a clearly scoped folder" of their work; the operator may give it any number of them. Each is read-only
# unless the operator also lets it write there (the operator, 2027-01-02). Its sandbox and `run` enforce it; its file tools
# show each one as shared/<label>/ (SHAFT_SHARED, a JSON object label -> path; SHAFT_SHARED_WRITE, the writable labels).
def _share_forbidden() -> tuple[Path, ...]:
    """SHAFT's own state: the project (instances, supervisor code), the supervisor's folder wherever it is now, and
    the battery's held-out items backup. Read at call time, not import time: SUP_DIR is moved by tests."""
    return PROJECT, SUP_DIR, HOME / "Library" / "Application Support" / "SHAFT"


def _shared_entries(value) -> list[dict]:
    """The stored grants as [{path, label, write?}], in the order granted; `write` is there only when true. Each keeps the label it was given when granted, so
    granting or removing another never renames it; a plain path (a grant written before v0.108.0, a single string or
    a list of them) takes its folder's name, or the next free -2, -3…"""
    if isinstance(value, str):
        value = [value] if value else []
    out: list[dict] = []
    for item in value if isinstance(value, list) else []:
        path = item.get("path") if isinstance(item, dict) else item
        if not isinstance(path, str) or not path:
            continue
        label = item.get("label") if isinstance(item, dict) else None
        taken = {e["label"] for e in out}
        if not isinstance(label, str) or not _LABEL.fullmatch(label) or label in taken | {".", ".."}:
            label = _free_label(Path(path).name, taken)
        write = isinstance(item, dict) and item.get("write") is True
        out.append({"path": path, "label": label, **({"write": True} if write else {})})
    return out


_LABEL = re.compile(r"[^/\x00]+")   # a label is one path segment, never . or ..


def _free_label(base: str, taken) -> str:
    """The folder's name as its shared/ label, with -2, -3… when another grant holds it already."""
    base = base if base and base not in (".", "..") else "root"
    label, n = base, 1
    while label in taken:
        n += 1
        label = f"{base}-{n}"
    return label


def shared_folders(name: str) -> dict[str, Path]:
    """The folders the operator lets this instance read (`shaft share <name> <folder>`), label -> path; {} for none."""
    return {e["label"]: Path(e["path"]) for e in _shared_entries(_tool_settings(name).get("shared"))}


def shared_writable(name: str) -> set[str]:
    """The labels of the shared folders this instance may also change (`shaft share <name> --write <folder>`)."""
    return {e["label"] for e in _shared_entries(_tool_settings(name).get("shared")) if e.get("write")}


def _on_disk(path: Path | str) -> Path:
    """The path as the disk spells it, links followed: macOS ignores case, and /System/Volumes/Data/Users is /Users too.
    The sandbox's rules ignore case as well, so a check of the spelling given would let another one through. A path that
    is not there: as resolved."""
    path = Path(path).expanduser().resolve()
    try:
        fd = os.open(path, getattr(os, "O_EVTONLY", 0x8000))     # for its name alone: needs no right to read it
    except OSError:
        return path
    try:
        return Path(os.fsdecode(fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), bytes(1024)).rstrip(b"\0")))
    except OSError:
        return path
    finally:
        os.close(fd)


def check_shared_folder(folder: Path | str) -> Path:
    """The resolved folder, if it may be shared: an existing directory that neither holds nor sits inside SHAFT's
    own state (other instances, the supervisor's folder, the battery's held-out items)."""
    path = _on_disk(folder)
    if not path.is_dir():
        raise ValueError(f"{path} is not a directory")
    for forbidden in map(_on_disk, _share_forbidden()):
        if path == forbidden or forbidden in path.parents or path in forbidden.parents:
            raise ValueError(f"{path} overlaps {forbidden}: SHAFT's own state is never shared")
    return path


# Where a file written is a program this Mac runs by itself, or a setting of one: outside the sandbox, as the operator.
_RUN_BY_THE_MAC = ("Applications", "Library", "bin")      # in the home


def _outside_home_writable(path: Path) -> bool:
    """Outside the home the places are named that may be written in, since the rest is the system's (/etc is
    /private/etc): a folder in /Users, one disk in /Volumes but not all of them, and one in this user's temporary folder."""
    if path.parts[1:2] in (("Users",), ("Volumes",)):
        return len(path.parts) > 2
    return _on_disk(tempfile.gettempdir()) in path.parents


def _cloud_drive(parts: tuple) -> bool:
    """A path in the home that is ~/Library by place and the operator's documents all the same: a cloud drive, or an
    app's folder in iCloud. Not iCloud as a whole nor Apple's own folders there but iCloud Drive: one holds the Shortcuts."""
    if parts[:2] == ("Library", "CloudStorage"):
        return True
    if parts[:2] != ("Library", "Mobile Documents") or len(parts) < 3:
        return False
    return parts[2] == "com~apple~CloudDocs" or not parts[2].startswith(("com~apple~", "iCloud~is~workflow"))


def leads_elsewhere(granted: Path | str) -> bool:
    """A granted path, resolved when granted, with a link on it now: it names another folder than the one granted."""
    return Path(granted).resolve() != Path(granted)


# In any folder, what the operator's own tools run or obey as soon as they are used there: git's hooks and settings,
# direnv's file, an editor's tasks, a coding assistant's commands.
OBEYED_NAMES = (".git", ".hg", ".svn", ".envrc", ".vscode", ".claude", ".mcp.json", ".cursor", ".idea", ".husky")
_LOOK_ENTRIES, _LOOK_S = 50_000, 3.0     # how far a folder is looked through for them


def _obeyed_inside(folder: Path) -> str | None:
    """Why this folder cannot be written in, or None: one of OBEYED_NAMES is somewhere in it, or not all of it could be
    looked through. Denying writes on the item alone is not enough: whoever may change the folder around it moves that
    out, changes the item there and moves it back. Names only, and no link is followed."""
    todo, seen, end = collections.deque([folder]), 0, time.monotonic() + _LOOK_S
    try:
        while todo:
            with os.scandir(todo.popleft()) as entries:
                for entry in entries:
                    seen += 1
                    if entry.name.casefold() in OBEYED_NAMES:
                        return (f"{entry.path} is in it, and programs on this Mac run or obey what is there. Move it out, "
                                "or share a folder without it")
                    if seen > _LOOK_ENTRIES or time.monotonic() > end:
                        return "it holds too many files to check them all. Share a smaller folder inside it"
                    if entry.is_dir(follow_symlinks=False):
                        todo.append(Path(entry.path))
    except OSError as e:
        return f"{e.filename or folder} could not be checked ({e.strerror or type(e).__name__})"
    return None


def write_refused(path: Path | str) -> str | None:
    """Why a folder shared for writing is read-only for now, in words for the operator, or None."""
    try:
        check_shared_write(Path(path))
    except ValueError as e:
        return str(e)
    return None


def check_shared_write(path: Path) -> None:
    """Refuse write access to a resolved folder whose files this Mac runs or obeys: hidden folders (.ssh, .config, .git),
    ~/Library but its cloud drives, the system's own, and any that holds one of OBEYED_NAMES. They may still be shared
    read-only. Checked when the operator allows it and again when each run or reply starts."""
    home = _on_disk(HOME)
    if path.is_relative_to(home):
        parts = path.relative_to(home).parts
        closed = parts[:1] and parts[0] in _RUN_BY_THE_MAC and not _cloud_drive(parts)
    else:
        parts, closed = path.parts[1:], not _outside_home_writable(path)
    if closed or any(p.startswith(".") for p in parts):
        raise ValueError(f"{path} can only be shared read-only: this Mac or its programs run or obey files kept there")
    if path.is_dir() and (why := _obeyed_inside(path)):
        raise ValueError(f"{path} can only be shared read-only: {why}")


def _check_nested(name: str, entries: list[dict]) -> None:
    """A read-only folder inside one it may change would be read-only in name alone: whoever can change a folder can move
    what is in it."""
    for outer in [_on_disk(e["path"]) for e in entries if e.get("write")]:
        for inner in [_on_disk(e["path"]) for e in entries if not e.get("write")]:
            if outer in inner.parents:
                raise ValueError(f"{inner} is inside {outer}, which {name} may change, so it cannot be read-only: make "
                                 f"{outer} read-only, or stop sharing {inner} by itself")


def add_shared_folder(name: str, folder: Path | str, write: bool | None = None) -> Path:
    """Let this instance read one more folder, and change what is in it with `write`. Already shared: `write` sets which
    of the two, None keeps it. Returns the resolved folder."""
    path = check_shared_folder(folder)
    if write:
        check_shared_write(path)

    def add(data: dict) -> None:
        entries = _shared_entries(data.get("shared"))
        entry = next((e for e in entries if e["path"] == str(path)
                      or not leads_elsewhere(e["path"]) and _on_disk(e["path"]) == path), None)
        if entry is None:
            entry = {"path": str(path), "label": _free_label(path.name, {e["label"] for e in entries})}
            entries.append(entry)
        entry["path"] = str(path)      # one stored in another spelling takes the disk's: the apps look it up by this path
        if write is not None:
            entry.pop("write", None)
            entry.update({"write": True} if write else {})
        _check_nested(name, entries)
        data["shared"] = entries
    _modify_tool_settings(name, add)
    return path


def remove_shared_folder(name: str, which: str | None = None) -> list[Path]:
    """Stop sharing one folder, or every folder (which=None). `which` with a / is a path (as granted, or as it resolves
    now: a folder deleted or moved since can still be removed); without one, a label (shared/<label>). Returns what was
    removed; a folder that is not shared is an error that lists the ones that are."""
    gone: list[Path] = []

    def remove(data: dict) -> None:
        entries = _shared_entries(data.get("shared"))
        if which is None:
            drop = entries
        elif "/" in (key := str(which).strip().removeprefix("shared/").rstrip("/")) or key.startswith("~"):
            wanted = {str(Path(which).expanduser()), str(Path(which).expanduser().resolve()), str(_on_disk(which))}
            drop = [e for e in entries if e["path"] in wanted]
        else:
            drop = [e for e in entries if e["label"] == key]
        if which is not None and not drop:
            held = ", ".join(f"{e['label']} ({e['path']})" for e in entries) or "none"
            raise ValueError(f"{which} is not shared with {name} (shared: {held})")
        gone[:] = [Path(e["path"]) for e in drop]
        data["shared"] = [e for e in entries if e not in drop] or None
    _modify_tool_settings(name, remove)
    return gone


# -- the operator's mail an instance may read ------------------------------------------------------
# an instance they pick reads the Gmail threads carrying a label they pick. No Gmail credential can
# be limited to a label, so the grant and the credential stay here and supervisor/mail.py enforces the label.
def mail_grants(name: str) -> list[dict]:
    """The labels this instance may read (`shaft mail <name> grant <alias> <label>`): [{account, label, draft?}].
    `draft` (`shaft mail <name> grant-draft <alias> <label>`) also lets it find, read, create and change
    covered drafts on that account (only the operator sends them); drafting implies reading,
    and removing it keeps the read."""
    raw = _tool_settings(name).get("mail")
    return [{"account": g["account"], "label": g["label"], **({"draft": True} if g.get("draft") is True else {})}
            for g in raw if isinstance(g, dict)
            and isinstance(g.get("account"), str) and isinstance(g.get("label"), str)] if isinstance(raw, list) else []


def set_mail_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                    named: dict | None = None) -> list[dict]:
    """One row per account/label: a later row for the same label replaces the earlier one (its draft flag with it)."""
    keep: dict[tuple[str, str], dict] = {}
    for g in grants:
        keep[(g["account"], g["label"])] = {"account": g["account"], "label": g["label"],
                                            **({"draft": True} if g.get("draft") is True else {})}
    result = list(keep.values())
    return _set_grant_rows(name, "mail", result, was, named, mail_grants, "account", "label")


def mail_watch(name: str) -> list[dict]:
    """The labels the mail watch (supervisor/watch.py) tells this instance about (`shaft mail <name> watch <alias>
    <label>`): [{account, label}]. An account with none here is watched under every label it may read, as before; one
    with some is watched under those alone, and only where its grants let it read them (a label granted, or the whole
    mailbox): the list narrows the watch, never the reads, and never widens either."""
    raw = _tool_settings(name).get("mail_watch")
    return [{"account": g["account"], "label": g["label"]} for g in raw if isinstance(g, dict)
            and isinstance(g.get("account"), str) and isinstance(g.get("label"), str)
            and g["label"] and g["label"] != "*"] if isinstance(raw, list) else []


def set_mail_watch(name: str, rows: list[dict]) -> list[dict]:
    """One row per account/label, in the order given."""
    return change_mail_watch(name, lambda _: rows)


def change_mail_watch(name: str, change) -> list[dict]:
    """`change(current rows) -> new rows`, read and written under the tools file's lock: two devices adding a label each
    at once keep both."""
    result: list[dict] = []

    def edit(data: dict) -> None:
        nonlocal result
        current = [{"account": g["account"], "label": g["label"]} for g in data.get("mail_watch") or []
                   if isinstance(g, dict) and isinstance(g.get("account"), str) and isinstance(g.get("label"), str)]
        keep: dict[tuple[str, str], dict] = {}
        for g in change(current):
            keep.setdefault((g["account"], g["label"]), {"account": g["account"], "label": g["label"]})
        result = list(keep.values())
        data["mail_watch"] = result or None
    _modify_tool_settings(name, edit)
    return result


# -- the operator's read-only Drive grants -----------------------------------------------------------------------
def gdrive_grants(name: str) -> list[dict]:
    from . import google
    raw = _tool_settings(name).get("gdrive")
    return [{"account": g["account"], "reach": g["reach"]} for g in raw if isinstance(g, dict)
            and isinstance(g.get("account"), str) and google.ALIAS_RE.fullmatch(g["account"])
            and g.get("reach") in ("own", "all")] if isinstance(raw, list) else []


def set_gdrive_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                      named: dict | None = None) -> list[dict]:
    from . import google
    keep: dict[str, dict] = {}
    for g in grants:
        if not google.ALIAS_RE.fullmatch(g["account"]) or g["reach"] not in ("own", "all"):
            raise ValueError("a Drive grant needs a Google account alias and reach own or all")
        keep[g["account"]] = {"account": g["account"], "reach": g["reach"]}
    result = list(keep.values())
    return _set_grant_rows(name, "gdrive", result, was, named, gdrive_grants, "account")


# -- the Google Docs an instance may propose changes to (gdoc_edit.py) ------------------------------------------------
def gdocs_grants(name: str) -> list[dict]:
    """[{account, file, name}]: each a document the operator chose; `name` is its title when chosen."""
    return _gdocs_rows(_tool_settings(name).get("gdocs"))


def _gdocs_rows(raw) -> list[dict]:
    from . import gdrive, google
    keep: dict[tuple[str, str], dict] = {}
    for g in raw if isinstance(raw, list) else []:
        if isinstance(g, dict) and isinstance(g.get("account"), str) and google.ALIAS_RE.fullmatch(g["account"]) \
                and isinstance(g.get("file"), str) and gdrive.FILE_RE.fullmatch(g["file"]):
            keep[g["account"], g["file"]] = {"account": g["account"], "file": g["file"],
                                             "name": " ".join(str(g.get("name") or g["file"]).split())[:200]}
    return list(keep.values())


def change_gdocs_grants(name: str, change) -> list[dict]:
    """Replace the grants by change(current), read and written under the settings' lock."""
    result: list[dict] = []

    def edit(data: dict) -> None:
        nonlocal result
        result = _gdocs_rows(change(_gdocs_rows(data.get("gdocs"))))
        data["gdocs"] = result or None
    with gdocs_lock(name):      # a revoke waits for a change being applied, and holds from then on
        _modify_tool_settings(name, edit)
    return result


def gdocs_lock(name: str):
    return _grant_lock(name, "gdocs")


@contextlib.contextmanager
def _grant_lock(name: str, lock_name: str):
    """Serialize grants and copy removal with broker download publication across processes."""
    import fcntl
    if not NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    locks = SUP_DIR / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with (locks / f"{lock_name}-{name}.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def first_reply_lock(name: str):
    """One holder at a time of `.supervisor/first-reply-<name>`, across processes: `shaft first-reply` reading and
    rewriting it, a named pause setting it to stay, and the web service's first answered reply reading it, acting on
    it (`shaft resume`) and removing it. Without it a rewrite could land after the consumer read the old choice and
    be removed with it."""
    return _grant_lock(name, "first-reply")


def gdrive_lock(name: str):
    return _grant_lock(name, "gdrive")


def gchat_lock(name: str):
    return _grant_lock(name, "gchat")


def shortcuts_lock(name: str):
    return _grant_lock(name, "shortcuts")


def apple_reminders_lock(name: str):
    return _grant_lock(name, "apple-reminders")


def apple_reminders_grants(name: str) -> list[dict]:
    raw = _tool_settings(name).get("apple_reminders")
    if not isinstance(raw, list):
        return []
    return list({g["list"]: g for g in raw if isinstance(g, dict)
                 and isinstance(g.get("list"), str) and g["list"]
                 and isinstance(g.get("name"), str)}.values())


def set_apple_reminders_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                               named: dict | None = None) -> None:
    result = list({g["list"]: {"list": g["list"], "name": g["name"]} for g in grants}.values())
    _set_grant_rows(name, "apple_reminders", result, was, named, apple_reminders_grants, "list")


def printing_lock(name: str):
    return _grant_lock(name, "printing")


def _remove_google_copies(name: str, folder: str, alias: str) -> None:
    from . import google
    if alias and not google.ALIAS_RE.fullmatch(alias):
        raise ValueError("invalid Google account alias")
    path = contained(instance_root(name), folder, *([alias] if alias else []))
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        if path.exists():
            raise


def remove_gdrive_copies(name: str, alias: str = "") -> None:
    _remove_google_copies(name, "gdrive", alias)


# -- the operator's Google Chat grants: read every conversation; `send` adds drafts sent on the operator's request ---
def gchat_grants(name: str) -> list[dict]:
    from . import google
    raw = _tool_settings(name).get("gchat")
    return [{"account": g["account"], **{k: True for k in ("send", "signed") if g.get(k) is True}} for g in raw
            if isinstance(g, dict) and isinstance(g.get("account"), str)
            and google.ALIAS_RE.fullmatch(g["account"])] if isinstance(raw, list) else []


def set_gchat_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                     named: dict | None = None) -> list[dict]:
    from . import google
    keep: dict[str, dict] = {}
    for g in grants:
        if not google.ALIAS_RE.fullmatch(g["account"]):
            raise ValueError("a Chat grant needs a Google account alias")
        keep[g["account"]] = {"account": g["account"], **{k: True for k in ("send", "signed") if g.get(k) is True}}
    result = list(keep.values())
    return _set_grant_rows(name, "gchat", result, was, named, gchat_grants, "account")


def meetings_grants(name: str) -> list[dict]:
    from . import google
    raw = _tool_settings(name).get("meetings")
    return [{"account": g["account"]} for g in raw if isinstance(g, dict)
            and (g == {"account": None} or isinstance(g.get("account"), str)
                 and google.ALIAS_RE.fullmatch(g["account"]))] if isinstance(raw, list) else []


def set_meetings_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                        named: dict | None = None) -> list[dict]:
    from . import google
    if any(not isinstance(g, dict) or "account" not in g or (g["account"] is None and len(g) != 1) for g in grants):
        raise ValueError("a meetings grant needs an account or explicit null")
    aliases = [g["account"] for g in grants]
    if aliases.count(None) > 1:
        raise ValueError("only one unfiled meetings grant is allowed")
    if any(not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias) for alias in aliases if alias is not None):
        raise ValueError("a meetings grant needs a Google account alias")
    result = [{"account": alias} for alias in dict.fromkeys(aliases)]
    return _set_grant_rows(name, "meetings", result, was, named, meetings_grants, "account")


def archive_grants(name: str) -> list[dict]:
    """The sections of the document archive this instance was given, as stored: archive_access.rights says which count."""
    raw = _tool_settings(name).get("archive")
    return [g for g in raw if isinstance(g, dict) and set(g) == {"section", "level", "generation", "store"}
            and all(isinstance(v, str) and v for v in g.values()) and g["level"] in ("read", "propose", "write")] \
        if isinstance(raw, list) else []


def set_archive_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                       named: dict | None = None) -> list[dict]:
    return _set_grant_rows(name, "archive", grants, was, named, archive_grants, "section")


# -- the operator's Shortcuts an instance may run (supervisor/shortcuts.py) ------------------------------------------
def shortcut_grants(name: str) -> list[dict]:
    """The shortcuts this instance may run (`shaft shortcuts <n> grant <shortcut>`): [{id, name (when granted)}]. By
    identifier: a rename keeps the grant, and a new shortcut that takes a granted one's old name does not get it."""
    from .shortcuts import ID_RE
    raw = _tool_settings(name).get("shortcuts")
    return [{"id": g["id"], "name": g.get("name") if isinstance(g.get("name"), str) else g["id"]}
            for g in raw if isinstance(g, dict) and isinstance(g.get("id"), str)
            and ID_RE.fullmatch(g["id"])] if isinstance(raw, list) else []


def set_shortcut_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                        named: dict | None = None) -> list[dict]:
    from .shortcuts import ID_RE
    keep: dict[str, dict] = {}
    for g in grants:
        if not isinstance(g.get("id"), str) or not ID_RE.fullmatch(g["id"]):
            raise ValueError("a shortcut grant needs the shortcut's identifier")
        keep[g["id"]] = {"id": g["id"], "name": str(g.get("name") or g["id"])}
    result = list(keep.values())
    from . import allowances
    if was is not None:
        was = [{**g, "name": g.get("name") or g["id"]} for g in was]

    def keep_access(rows):
        # A grant given back starts with no allowances.
        allowances.keep_access(name, "confirm", {g["id"] for g in rows if isinstance(g, dict)
                                                and isinstance(g.get("id"), str) and ID_RE.fullmatch(g["id"])})

    return _set_grant_rows(name, "shortcuts", result, was, named, shortcut_grants, "id", before_write=keep_access)


def claude_notes(name: str) -> bool:
    """Whether the operator lets his Claude sessions leave notes in this instance's inbox (claude_notes.py)."""
    return _tool_settings(name).get("claude_notes") is True


def set_claude_notes(name: str, on: bool) -> None:
    _update_tool_settings(name, claude_notes=True if on else None)


def reminders_enabled(name: str) -> bool:
    """Whether the operator lets this instance make and manage reminders (reminders.py); off by default."""
    return _tool_settings(name).get("reminders") is True


def set_reminders_enabled(name: str, on: bool) -> None:
    _update_tool_settings(name, reminders=True if on else None)


def event_threads_enabled(name: str) -> bool:
    """Whether the operator has this instance's relevant calendar events opened as threads it prepares
    (event_threads.py); off by default, and only with a calendar grant."""
    return _tool_settings(name).get("event_threads") is True


def set_event_threads_enabled(name: str, on: bool) -> None:
    _update_tool_settings(name, event_threads=True if on else None)


def event_threads_quiet(name: str) -> bool:
    return _tool_settings(name).get("event_threads_quiet") is True


def wake_on_messages(name: str) -> bool:
    """Whether the operator allows messages from other instances to wake this one at interval zero."""
    return _tool_settings(name).get("wake_on_messages") is True


def set_wake_on_messages(name: str, on: bool) -> None:
    _update_tool_settings(name, wake_on_messages=True if on else None)


def plan_fallback(name: str) -> bool:
    return _tool_settings(name).get("plan_fallback") is not False


def set_plan_fallback(name: str, on: bool) -> None:
    _update_tool_settings(name, plan_fallback=None if on else False)


def location_enabled(name: str) -> bool:
    """Whether the operator lets this instance see his location as his iPhone and Mac share it (location.py); off by
    default."""
    return _tool_settings(name).get("location") is True


def set_location_enabled(name: str, on: bool) -> None:
    _update_tool_settings(name, location=True if on else None)


def remarkable_enabled(name: str) -> bool:
    """Whether the operator lets this instance send documents to his reMarkable and read his annotations back
    (remarkable.py, `shaft remarkable <n> on`); off by default."""
    return _tool_settings(name).get("remarkable") is True


def set_remarkable_enabled(name: str, on: bool) -> None:
    _update_tool_settings(name, remarkable=True if on else None)


def _valid_printer_name(value) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 127 and not value.startswith("-")
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value))


def printer_grants(name: str) -> list[str]:
    """The printers on this Mac that this instance may print on (`shaft printing <n> allow <printer>`), in grant order
    and deduplicated. The legacy plain switch (printing: true) reads as nothing granted: the operator chooses the
    printers again."""
    raw = _tool_settings(name).get("printing")
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(p for p in raw if _valid_printer_name(p)))


def set_printer_grants(name: str, names: list[str], *, was: list[str] | None = None,
                       named: str | None = None) -> list[str]:
    if isinstance(names, (str, bytes)):
        raise ValueError("printer grants must be a list of printer names")
    result: list[str] = []
    seen: set[str] = set()
    for p in names:
        if not _valid_printer_name(p):
            raise ValueError(f"invalid printer name {p!r}")
        if p not in seen:
            seen.add(p)
            result.append(p)
    return _set_grant_rows(name, "printing", result, was, named, printer_grants)


def printing_enabled(name: str) -> bool:
    """Whether the operator lets this instance print on any of this Mac's printers (printing.py); off by default."""
    return bool(printer_grants(name))


def _browser_tabs_settings(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    never = raw.get("never")
    return {"on": raw.get("on") is True, "alone": raw.get("alone") is True,
            "act": raw.get("on") is True and raw.get("act") is True,
            "never": [host for host in never if isinstance(host, str)] if isinstance(never, list) else []}


def browser_tabs_settings(name: str) -> dict:
    return _browser_tabs_settings(_tool_settings(name).get("browser_tabs"))


def set_browser_tabs(name: str, action: str, value: str = "") -> None:
    from .tabs import hostname

    if action in ("never", "allow"):
        value = hostname(value)
    elif not ((action in ("on", "off") and not value) or (action in ("alone", "act") and value in ("on", "off"))):
        raise ValueError("Use on, off, alone on|off, act on|off, never <host> or allow <host>.")

    def change(data: dict) -> None:
        grant = _browser_tabs_settings(data.get("browser_tabs"))
        if action in ("on", "off"):
            grant["on"] = action == "on"
            if not grant["on"]:
                grant["act"] = False
        elif action in ("alone", "act"):
            if action == "act" and value == "on" and not grant["on"]:
                raise ValueError("Turn on browser tab access first.")
            grant[action] = value == "on"
        else:
            never = set(grant["never"])
            if action == "never":
                never.add(value)
            else:
                never.discard(value)
            grant["never"] = sorted(never)
        data["browser_tabs"] = grant

    _modify_tool_settings(name, change)


def _screen_grant(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    never = raw.get("never")
    return {"on": raw.get("on") is True, "alone": raw.get("alone") is True,
            "never": [app for app in never if isinstance(app, str)] if isinstance(never, list) else []}


def screen_settings(name: str) -> dict:
    """Whether the instance may look at the operator's Mac screen (screen.py): on, also while it works alone, and the
    apps never captured (bundle ids). Off by default."""
    return _screen_grant(_tool_settings(name).get("screen"))


def set_screen(name: str, action: str, value: str = "") -> None:
    from .screen import bundle_id

    if action in ("never", "allow"):
        value = bundle_id(value)
    elif not ((action in ("on", "off") and not value) or (action == "alone" and value in ("on", "off"))):
        raise ValueError("Use on, off, alone on|off, never <bundle id> or allow <bundle id>.")

    def change(data: dict) -> None:
        grant = _screen_grant(data.get("screen"))
        if action in ("on", "off"):
            grant["on"] = action == "on"
        elif action == "alone":
            grant["alone"] = value == "on"
        else:
            never = set(grant["never"])
            (never.add if action == "never" else never.discard)(value)
            grant["never"] = sorted(never)
        data["screen"] = grant

    _modify_tool_settings(name, change)


def remove_gchat_copies(name: str, alias: str = "") -> None:
    _remove_google_copies(name, "gchat", alias)


# -- the operator's Signal and WhatsApp conversations an instance may read (supervisor/messengers.py) ----------------
def messenger_grants(name: str) -> list[dict]:
    """What this instance may read (`shaft messenger <name> grant <app> <conversation>|--all`): [{app, chat, id, name}].
    `chat` is the conversation's own key, or "*" for every conversation of the app; `id` is where its downloads are and
    `name` what it was called when granted, for the operator's lists."""
    from .messengers import ALL, APPS
    raw = _tool_settings(name).get("messenger")
    return [{"app": g["app"], "chat": g["chat"], "id": str(g.get("id") or ALL), "name": str(g.get("name") or g["chat"])}
            for g in raw if isinstance(g, dict) and g.get("app") in APPS
            and isinstance(g.get("chat"), str) and g["chat"]] if isinstance(raw, list) else []


def set_messenger_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                         named: dict | None = None) -> list[dict]:
    from .messengers import ALL, APPS
    keep: dict[tuple[str, str], dict] = {}
    for g in grants:
        if g.get("app") not in APPS or not isinstance(g.get("chat"), str) or not g["chat"]:
            raise ValueError("a messenger grant needs signal or whatsapp, and a conversation")
        keep[(g["app"], g["chat"])] = {"app": g["app"], "chat": g["chat"], "id": str(g.get("id") or ALL),
                                       "name": str(g.get("name") or g["chat"])}
    result = list(keep.values())
    return _set_grant_rows(name, "messenger", result, was, named, messenger_grants, "app", "chat")


def messenger_lock(name: str):
    return _grant_lock(name, "messenger")


def remove_messenger_copies(name: str) -> None:
    """Delete the downloads of every conversation no longer granted (call it once the grants are saved)."""
    from .messengers import ALL, APPS
    grants = messenger_grants(name)
    for app in APPS:
        held = {g["id"] for g in grants if g["app"] == app}
        if any(g["app"] == app and g["chat"] == ALL for g in grants):
            continue
        folder = contained(instance_root(name), "messenger", app)
        try:
            found = list(folder.iterdir())
        except FileNotFoundError:
            continue
        for path in found:
            if path.name not in held:
                shutil.rmtree(contained(instance_root(name), "messenger", app, path.name))


# -- the operator's calendars an instance may read ----------------------------------------------
# several instances, each with its own grants, one calendar per grant, full event details. A
# calendar token opens every calendar the account can see, so the grant stays here and supervisor/calendar.py makes
# every API call name a granted calendar. Stored by calendar ID (it survives a rename), with its title at grant time.
def calendar_grants(name: str) -> list[dict]:
    """The calendars this instance may read (`shaft calendar <name> grant <alias> <calendar>`):
    [{account, calendar (its ID), name (its title when granted), write?}].
    Write implies read because both levels share one record; removing write keeps read."""
    raw = _tool_settings(name).get("calendar")
    return [{"account": g["account"], "calendar": g["calendar"], "name": g.get("name") or g["calendar"],
             **({"write": True} if g.get("write") is True else {})}
            for g in raw if isinstance(g, dict) and isinstance(g.get("account"), str)
            and isinstance(g.get("calendar"), str) and g["calendar"]] if isinstance(raw, list) else []


def set_calendar_grants(name: str, grants: list[dict], *, was: list[dict] | None = None,
                        named: dict | None = None) -> list[dict]:
    keep: list[dict] = []
    for g in grants:
        g = {"account": g["account"], "calendar": g["calendar"], "name": g.get("name") or g["calendar"],
             **({"write": True} if g.get("write") is True else {})}
        if not any((k["account"], k["calendar"]) == (g["account"], g["calendar"]) for k in keep):
            keep.append(g)
    return _set_grant_rows(name, "calendar", keep, was, named, calendar_grants, "account", "calendar")


# -- an instance's own keys ---------------------------------------------------------------------------
# Its own ("they should have their own key and be able to manage them"), kept in its
# folder at secrets/secrets.json — but handled only by the supervisor: the instance stores, lists and
# deletes keys through broker tools, and names a key in http_request for the broker to add. Its sandbox,
# plugins and `run` cannot read the file, so a value never comes back into its context (prompts may go to
# a cloud model; fetched pages may try to talk it into sending a key elsewhere). Never committed, never
# copied into another instance, never shown to the coder.
SECRETS_DIR = "secrets"
SECRET_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")


class KeyStoreUnreadable(ValueError):
    """The key store is there but is not a JSON object of keys: nothing may be written over it."""


def read_secrets(root: Path, strict: bool = False) -> dict[str, dict]:
    """The instance's keys ({} when it has none), read without following a link anywhere (read_beneath). A store that
    is there but cannot be read — not JSON, a link, a pipe, too big — is logged loudly and reads as {} for a use of a
    key, or raises KeyStoreUnreadable when `strict` (every change: store, delete). Until 2026-10-24 it read as {} for
    changes too, so the next `shaft secret set` replaced every key with one (B10)."""
    path = Path(root) / SECRETS_DIR / "secrets.json"
    try:
        store = json.loads(read_beneath(root, [SECRETS_DIR, "secrets.json"]))
        if not isinstance(store, dict) or not all(isinstance(e, dict) for e in store.values()):
            raise ValueError("not a JSON object of keys")
        return store
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnsafePath) as e:   # TooBig is a ValueError
        why = f"{path} cannot be read as a key store ({type(e).__name__}: {e})"
        log(f"KEY STORE UNREADABLE: {why}; its keys are not used until it is repaired by hand")
        if strict:
            raise KeyStoreUnreadable(f"{why}; nothing was changed — repair or remove the file by hand") from None
        return {}


@contextlib.contextmanager
def _secrets_lock(root: Path):
    """One change to an instance's key store at a time, across processes (the broker's secret_set and secret_delete,
    `shaft secret`): each reads the store, changes one key and writes it back, and two at once lost one of them."""
    import fcntl
    locks = SUP_DIR / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(Path(root).resolve()).encode()).hexdigest()[:16]
    with (locks / f"secrets-{digest}.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _change_secrets(root: Path, change) -> dict:
    """Read, change (`change(store)` edits it in place and returns False for "nothing to write") and write the store,
    under its lock; never over a store that cannot be read."""
    with _secrets_lock(root):
        store = read_secrets(root, strict=True)
        if change(store) is not False:
            _write_secrets(root, store)
        return store


class KeyExists(ValueError):
    pass


class GoogleKeyRefused(ValueError):
    pass


def _key_host(host: str) -> str:
    if not isinstance(host, str) or any(ord(c) < 32 or ord(c) == 127 for c in host):
        raise ValueError("Each host must be a valid hostname or URL.")
    host = host.strip().lower().removesuffix(".")       # http_request compares the name without its root dot
    try:
        if "://" in host:
            parts = urllib.parse.urlsplit(host)
            if "@" in parts.netloc:                     # https://api.github.com@evil.example is evil.example
                raise UnicodeError
            host = (parts.hostname or "").removesuffix(".")
        if "%" not in host:
            return str(ipaddress.ip_address(host))
    except UnicodeError:
        raise ValueError("Each host must be a valid hostname or URL, without a user name.") from None
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("Each host must be a valid hostname or URL.") from None
    if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                  for label in host.split(".")):
        raise ValueError("Each host must be a valid hostname or URL.")
    return host


def key_allows(entry: dict, host: str) -> bool:
    """Whether a key may go to the host of a request, however either is spelt (a root dot, an international name, a
    long IPv6 address)."""
    if host in entry["hosts"]:
        return True
    try:
        return _key_host(host) in entry["hosts"]
    except ValueError:
        return False


def validate_secret(key: str, value: str, hosts: list[str], header: str, scheme: str) -> tuple[str, list[str]]:
    """Validate a new key and return its trimmed value and canonical hosts. Never include a value in a refusal."""
    if not isinstance(key, str) or not SECRET_NAME_RE.fullmatch(key):
        raise ValueError("A key name must start with a lowercase letter and have at most 41 lowercase letters, "
                         "digits, - or _.")
    value = value.strip() if isinstance(value, str) else ""       # a pasted key often ends in a line break
    if not re.fullmatch(r"[ -~]+", value):
        raise ValueError("A key value must be one non-empty line of printable ASCII.")
    hosts = [h for h in hosts if not isinstance(h, str) or h.strip()] if isinstance(hosts, (list, tuple)) else []
    if not hosts:
        raise ValueError("A key needs at least one host it may be sent to.")
    hosts = sorted({_key_host(h) for h in hosts})
    if not isinstance(header, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header):
        raise ValueError("The header must be an HTTP header token.")
    if not isinstance(scheme, str) or not re.fullmatch(r"[ -~]*", scheme):
        raise ValueError("The scheme must contain only printable ASCII.")
    return value, hosts


def store_secret(root: Path, key: str, value: str, hosts: list[str], header: str = "Authorization",
                 scheme: str = "Bearer", *, refuse_existing: bool = False, protect_google: bool = False) -> None:
    value, hosts = validate_secret(key, value, hosts, header, scheme)
    entry = {"value": value, "hosts": hosts, "header": header, "scheme": scheme,
             "created": datetime.now().isoformat(timespec="seconds")}

    def put(store: dict) -> None:
        if (store.get(key) or {}).get("kind") == "account":
            raise KeyExists("An account already uses that name.")
        if protect_google and is_google_key(store.get(key)):
            raise GoogleKeyRefused("This key is your Google login, made by the operator, and cannot be replaced here.")
        if protect_google and (store.get(key) or {}).get("kind") == "login":     # logins.py
            raise GoogleKeyRefused("This key is a login with a password: it is filled in as a login, not replaced by a key.")
        if refuse_existing and key in store:
            raise KeyExists("A key with that name is already there.")
        store[key] = entry

    _change_secrets(root, put)


def store_google_key(root: Path, key: str, data: dict) -> None:
    """An instance's own Google login, made by `shaft secret <name> google`: a refresh token the
    broker turns into an access token and adds like any key, only to its hosts. It has no `value`: the token it adds
    is made per run and never stored."""
    if not SECRET_NAME_RE.match(key):
        raise ValueError("a key name is lowercase letters, digits, - or _ (e.g. gmail)")
    hosts = sorted({str(h).strip().lower() for h in data.get("hosts") or [] if str(h).strip()})
    missing = [f for f in ("client", "address", "refresh_token", "scope") if not str(data.get(f) or "").strip()]
    if data.get("kind") != "google" or missing or not hosts:
        raise ValueError(f"a Google key needs kind google, hosts and {', '.join(missing) or 'its login'}")
    entry = {"kind": "google", "client": data["client"], "address": data["address"],
             "refresh_token": data["refresh_token"], "scope": data["scope"], "hosts": hosts,
             "header": "Authorization", "scheme": "Bearer",
             "created": data.get("created") or datetime.now().isoformat(timespec="seconds")}
    def put(store):
        if (store.get(key) or {}).get("kind") == "account":
            raise KeyExists("An account already uses that name.")
        store[key] = entry

    _change_secrets(root, put)


def is_google_key(entry: dict | None) -> bool:
    return bool(entry) and entry.get("kind") == "google"


def describe_key(key: str, entry: dict) -> str:
    """One line about a key, never its value: what `secret_list` and `shaft secret <name> list` show."""
    from . import accounts, logins
    if accounts.is_account(entry):
        return accounts.describe(key, entry)
    if logins.is_login(entry):
        return logins.describe(key, entry)
    stored = f"stored {str(entry.get('created', '?'))[:16]}"
    if is_google_key(entry):
        from .google import SCOPE_NAMES
        granted = ", ".join(SCOPE_NAMES.get(s, s) for s in str(entry.get("scope") or "").split())
        return (f"{key}: Google account {entry.get('address', '?')} ({granted or 'no scope'}; refreshed by the "
                f"supervisor) · hosts {', '.join(entry['hosts'])} · {stored}")
    return (f"{key}: hosts {', '.join(entry['hosts'])} · {entry.get('header')} {entry.get('scheme', '')}".rstrip()
            + f" · {stored}")


def delete_secret(root: Path, key: str) -> bool:
    return _delete_secret(root, key, instance=False)


def delete_instance_secret(root: Path, key: str) -> bool:
    return _delete_secret(root, key, instance=True)


def _delete_secret(root: Path, key: str, *, instance: bool, account_only=False) -> bool:
    from . import accounts, logins
    found = False

    def drop(store: dict) -> bool:
        nonlocal found
        entry = store.get(key)
        if account_only and not accounts.is_account(entry):
            return False
        if accounts.is_account(entry):
            if instance and entry.get("state") != "new":
                raise ValueError("Only the operator can delete an account after its password has been used.")
            # Made again under the same name, it would be approved as the one the operator saw.
            if instance and any(logins.is_login(login) and any((login.get(part) or {}).get("account") == key
                                                               for part in ("recipe", "proposed") if isinstance(login.get(part), dict))
                                for login in store.values()):
                raise ValueError("A login uses this account: delete that login first.")
            for login in store.values():
                if logins.is_login(login) and logins.sound(login) and (login.get("recipe") or {}).get("account") == key:
                    logins.account_removed(login)
        found = store.pop(key, None) is not None
        return found                                 # False: not there, nothing to write
    _change_secrets(root, drop)
    return found


def _write_secrets(root: Path, store: dict) -> None:
    """The whole store or none of it: written to a new 0600 file beside it, flushed to disk, then renamed over it —
    never truncated and rewritten in place, where a crash halfway left a store that read as empty (B10). Every
    component is opened without following a link (open_beneath), the rename too (it replaces a link, never its
    target). Called under _secrets_lock."""
    safe_mkdir(root, SECRETS_DIR)
    tmp = f".secrets.json.{os.getpid()}.{os.urandom(4).hex()}"
    fd = open_beneath(root, [SECRETS_DIR, tmp], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    dfd = None
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(json.dumps(store, indent=1).encode())
            f.flush()
            os.fsync(f.fileno())
        dfd = dir_beneath(root, [SECRETS_DIR])
        os.rename(tmp, "secrets.json", src_dir_fd=dfd, dst_dir_fd=dfd)   # atomic; os.replace takes no dir_fd here
        os.fsync(dfd)
    except BaseException:
        try:
            if dfd is None:
                dfd = dir_beneath(root, [SECRETS_DIR])
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise
    finally:
        if dfd is not None:
            os.close(dfd)


def set_tool(name: str, tool: str, on: bool) -> set[str]:
    off: set[str] = set()

    def change(data: dict) -> None:
        off.update(_tools_off(name, data))
        if on:
            off.discard(tool)
        else:
            off.add(tool)
        data["off"] = sorted(off)

    _modify_tool_settings(name, change)
    return off


def journal_entries(root: Path) -> list[str]:
    text = safe_read(root, "memory/journal.md", "")
    return [b.strip() for b in text.split("\n---\n") if b.strip().startswith("## ")]


class UnsafePath(Exception):
    pass


class TooBig(ValueError):
    """A file in an instance's folder bigger than the read allows."""


class TreeTooBig(Exception):
    """A walk of an instance's folder past its Budget: never taken for an empty or a complete answer."""


@dataclasses.dataclass
class Budget:
    """What walks of an instance's folder may take (walk_beneath): files and folders, bytes read in all, folder
    depth. A field left None is its knob's value when the budget is made. Walks given the same budget share it: each
    takes what it uses from `files` and `total`."""
    files: int | None = None
    total: int | None = None
    depth: int | None = None

    def __post_init__(self):
        self.files = TREE_MAX_FILES if self.files is None else self.files
        self.total = SNAPSHOT_MAX_MB * 2**20 if self.total is None else self.total
        self.depth = TREE_MAX_DEPTH if self.depth is None else self.depth


def contained(root: Path, *parts: str) -> Path:
    """A path inside an instance folder that is safe for the (unsandboxed) supervisor to write.

    Instances can create symlinks in their own folder; following one would let an instance aim a
    supervisor write anywhere on the Mac. So no component may be a symlink, and the result must
    resolve inside the folder. A check, not a guarantee: the instance can swap a link in after it, so a
    read or write goes through the descriptor helpers below (open_beneath), which leave no between."""
    root = Path(root)
    if root.is_symlink():
        raise UnsafePath(f"{root} is a symlink")
    path = root.joinpath(*parts)
    probe = root
    for part in path.relative_to(root).parts:
        probe = probe / part
        if probe.is_symlink():
            raise UnsafePath(f"{probe} is a symlink; the supervisor does not follow links inside instances")
    if path.resolve() != root.resolve() and root.resolve() not in path.resolve().parents:
        raise UnsafePath(f"{path} resolves outside {root}")
    return path


def open_beneath(root: Path, parts, flags: int, mode: int = 0o644, make_dirs: bool = False) -> int:
    """A descriptor for root/parts, opened one component at a time from the folder down, none of them followed if it
    is a link (O_NOFOLLOW on each directory, through its parent's descriptor). Checking a path and then opening it by
    name lets an instance swap a link in between (Codex review, 2026-10-19); this leaves no between. UnsafePath if a
    component is a link, not a directory, or not a plain name."""
    import errno
    parts = [str(p) for p in parts]
    if not parts or any(p in ("", ".", "..") or "/" in p for p in parts):
        raise UnsafePath(f"{'/'.join(parts)!r} is not a plain path below {root}")
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise UnsafePath(f"{root}: {e.strerror}") from None
    try:
        for part in parts[:-1]:
            if make_dirs:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return os.open(parts[-1], flags | os.O_NOFOLLOW, mode, dir_fd=fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise UnsafePath(f"{root}/{'/'.join(parts)}: a link on the way; the supervisor does not follow links "
                             "inside instances") from None
        raise
    finally:
        os.close(fd)


def dir_beneath(root: Path, parts=(), make: bool = False) -> int:
    """A descriptor for the folder root/parts (root itself when parts is empty), opened like open_beneath: no
    component followed if it is a link. `make`: each missing folder is created first, through its parent's
    descriptor."""
    parts = [str(p) for p in parts]
    if make and parts:
        parent = dir_beneath(root, parts[:-1], make=True)
        try:
            os.mkdir(parts[-1], 0o755, dir_fd=parent)
        except FileExistsError:
            pass
        finally:
            os.close(parent)
    if parts:
        return open_beneath(root, parts, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise UnsafePath(f"{root}: {e.strerror}") from None


def _open_file_beneath(root: Path, parts, flags: int, mode: int = 0o644, make_dirs: bool = False) -> int:
    """open_beneath for a plain file. Non-blocking, then checked: a pipe planted in its place would hang the
    supervisor on a read nobody writes or a write nobody reads, so a pipe, a device or a folder is refused."""
    import errno
    import stat
    try:
        fd = open_beneath(root, parts, flags | os.O_NONBLOCK, mode, make_dirs)
    except OSError as e:
        if e.errno == errno.ENXIO:   # a pipe with no reader, opened to write
            raise UnsafePath(f"{root}/{'/'.join(map(str, parts))} is not a plain file") from None
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise UnsafePath(f"{root}/{'/'.join(map(str, parts))} is not a plain file")
    return fd


def file_stamp(path: Path, rel: str | None = None) -> tuple | None:
    """Cache stamp for a trusted path, or for a plain file beneath path with no links followed when rel is given."""
    if rel is None:
        try:
            st = path.stat()
        except OSError:
            return None
    else:
        try:
            fd = _open_file_beneath(path, Path(rel).parts, os.O_RDONLY)
        except (FileNotFoundError, UnsafePath):
            return None
        try:
            st = os.fstat(fd)
        finally:
            os.close(fd)
    return _stat_stamp(st)


def _stat_stamp(st: os.stat_result) -> tuple:
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def read_beneath(root: Path, parts, limit: int | None = None) -> bytes:
    """A regular file's bytes, opened with open_beneath (no link followed anywhere); TooBig (a ValueError) past
    `limit` bytes, SHAFT_FILE_READ_MAX_MB when it is None. At most limit + 1 bytes are ever read: the size the file
    had when it was opened says nothing of what it holds by the time it is read."""
    limit = FILE_READ_MAX_MB * 2**20 if limit is None else limit
    with os.fdopen(_open_file_beneath(root, parts, os.O_RDONLY), "rb") as f:
        size = os.fstat(f.fileno()).st_size
        data = _read_upto(f, limit + 1) if size <= limit else b""
        if size > limit or len(data) > limit:
            raise TooBig(f"{max(size, len(data))} bytes, more than {limit}")
        return data


def _read_upto(f, n: int) -> bytes:
    """At most n bytes of f, in chunks: f.read(n) would set aside all n bytes first, however small the file."""
    chunks, got = [], 0
    while got < n and (chunk := f.read(min(2**20, n - got))):
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def safe_read_bytes(root: Path, rel: str, default: bytes | None = None, limit: int | None = None) -> bytes:
    """The bytes of the plain file root/rel, read with read_beneath: no component followed if it is a link. How the
    unsandboxed supervisor reads anything in an instance folder that it copies, shows or sends on: the instance can
    plant a link anywhere in its folder, and reading through one hands it — or a judge's cloud model, or the
    operator's pages — any file the supervisor can read (Codex review B1, 2026-10-24: a journal swapped for a link was
    copied into the instance's own journal.rejected-*.md). `default`, when given, stands for a file that is missing
    or is not a plain file reached without a link (or is past the limit): to its reader a link is no file at all.
    Without it: OSError (FileNotFoundError), UnsafePath or TooBig."""
    try:
        return read_beneath(root, Path(rel).parts, limit)
    except (FileNotFoundError, UnsafePath, TooBig):
        if default is None:
            raise
        return default


def safe_read(root: Path, rel: str, default: str | None = None, errors: str = "strict") -> str:
    """safe_read_bytes as UTF-8 text."""
    try:
        return read_beneath(root, Path(rel).parts).decode("utf-8", errors)
    except (FileNotFoundError, UnsafePath, TooBig):
        if default is None:
            raise
        return default


def list_beneath(root: Path, rel: str = "") -> list[str]:
    """The names in the folder root/rel, opened like open_beneath: [] if it is missing or reached through a link
    (never the listing of the folder a link points to). An entry may itself be a link: safe_read refuses one."""
    try:
        fd = dir_beneath(root, Path(rel).parts)
    except (FileNotFoundError, UnsafePath):
        return []
    try:
        return sorted(os.listdir(fd))
    finally:
        os.close(fd)


def set_aside(root: Path, rel: str, name: str) -> str:
    """Rename root/rel to `name` in the same folder, through the folder's descriptor: the entry itself is moved — a
    link, never what it points to — and nothing is read. Returns the new path, relative to root."""
    parts = Path(rel).parts
    fd = dir_beneath(root, parts[:-1])
    try:
        os.rename(parts[-1], name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)
    return str(Path(*parts[:-1], name))


def unlink_beneath(root: Path, rel: str) -> bool:
    """Remove root/rel — a link itself, never what it points to — through its folder's descriptor. False if it is
    not there, is a folder, or its folder is reached through a link (nothing in that folder is touched)."""
    import stat
    parts = Path(rel).parts
    try:
        fd = dir_beneath(root, parts[:-1])
    except (FileNotFoundError, UnsafePath):
        return False
    try:
        if stat.S_ISDIR(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode):
            return False
        os.unlink(parts[-1], dir_fd=fd)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(fd)


class _Capped:
    """A file of a walk, readable up to what is left of the walk's byte budget (one byte more is a TreeTooBig)."""

    def __init__(self, f, left: int, what: str):
        self.f, self.left, self.used, self.what = f, left, 0, what

    def read(self, n: int = -1) -> bytes:
        room = self.left - self.used + 1
        data = _read_upto(self.f, room) if n is None or n < 0 else self.f.read(min(n, room))
        self.used += len(data)
        if self.used > self.left:
            raise TreeTooBig(f"{self.what}: past what is left of the walk's byte budget ({self.left} bytes)")
        return data

    def fileno(self) -> int:
        return self.f.fileno()


def walk_beneath(root: Path, rel: str = "", skip=lambda rel: False, links: bool = False, budget: Budget | None = None,
                 check=None, others: bool = False):
    """What is below the folder root/rel, opened through descriptors and nothing followed: (path, None) for a folder
    (before what is in it), (path, file) for a plain file, open to read until the next item, and with `links`
    (path, its target) for a link — the link itself, never what it points to. A pipe or a socket, and a link without
    `links`, are passed over — with `others`, (path, its file type, an int: stat.S_IFMT) for anything else, so a
    reader that must not miss one (the gate) sees it. skip(path) leaves out a path and everything below it; check(), if given, runs before
    each entry (a deadline, an interrupt). Paths are relative to root/rel. One folder is open at a time, listed
    whole and then closed — no recursion holding a descriptor per level — and the walk stays inside `budget`
    (files and folders, bytes read from its files, depth), else TreeTooBig. How the unsandboxed supervisor reads a
    whole folder an instance writes: an exam's copy, a trial's diff, the gate's snapshot. FileNotFoundError, or
    UnsafePath when root/rel is not a folder reached without a link, is raised here, before anything is walked."""
    budget = budget or Budget()
    base = [str(p) for p in Path(rel).parts]
    os.close(dir_beneath(root, base))
    return _walk(root, base, skip, links, budget, check, others)


def _walk(root: Path, base: list[str], skip, links: bool, budget: Budget, check, others: bool = False):
    import errno
    import stat
    stack = [()]
    while stack:
        at = stack.pop()
        try:
            fd = dir_beneath(root, [*base, *at])
        except (FileNotFoundError, UnsafePath):
            if not at:
                raise
            continue   # removed, or swapped for a link, since it was listed: passed over
        try:
            for entry in sorted(os.listdir(fd)):
                path = "/".join([*at, entry])
                if skip(path):
                    continue
                if check:
                    check()
                try:
                    mode = os.stat(entry, dir_fd=fd, follow_symlinks=False).st_mode
                    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode) or (stat.S_ISLNK(mode) and links)):
                        if others and not stat.S_ISLNK(mode):
                            yield path, stat.S_IFMT(mode)
                        continue
                    budget.files -= 1
                    if budget.files < 0:
                        raise TreeTooBig(f"{root}: more files and folders than the walk may take")
                    if stat.S_ISDIR(mode):
                        if len(at) + 1 > budget.depth:
                            raise TreeTooBig(f"{root}/{path}: more than {budget.depth} folders deep")
                        yield path, None
                        stack.append((*at, entry))
                    elif stat.S_ISREG(mode):
                        ffd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                        with os.fdopen(ffd, "rb") as f:
                            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                                continue
                            capped = _Capped(f, budget.total, f"{root}/{path}")
                            yield path, capped
                            budget.total -= capped.used
                    else:
                        yield path, os.readlink(entry, dir_fd=fd)
                except (FileNotFoundError, NotADirectoryError):
                    continue   # removed, or swapped for something else, since it was listed: passed over
                except OSError as e:
                    if e.errno != errno.ELOOP:   # swapped for a link since it was listed: passed over
                        raise
        finally:
            os.close(fd)


def read_tree(root: Path, rel: str = "", skip=lambda rel: False, budget: Budget | None = None) -> dict[str, bytes]:
    """{path: bytes} of every plain file below root/rel (walk_beneath: nothing followed, inside the budget)."""
    return {path: f.read() for path, f in walk_beneath(root, rel, skip, budget=budget) if f is not None}


def reserved(root: Path, rel: str, names) -> bool:
    """Whether root/rel is one of root's top-level `names` (secrets/, .git, logs/ …) or below one — decided by what
    it is, not how it is spelt: the volume is case-insensitive (`Secrets/secrets.json` opens `secrets/secrets.json`) and
    folds Unicode, so the first component is compared case-folded, and by device and inode with each reserved entry
    there (lstat: no link followed)."""
    parts = Path(rel).parts
    if not parts:
        return False
    if parts[0].casefold() in {n.casefold() for n in names}:
        return True
    try:
        st = os.lstat(Path(root) / parts[0])
    except OSError:
        return False
    for n in names:
        try:
            r = os.lstat(Path(root) / n)
        except OSError:
            continue
        if (r.st_dev, r.st_ino) == (st.st_dev, st.st_ino):
            return True
    return False


def link_stays_inside(path: str, target: str) -> bool:
    """Whether a link at `path` (relative to the top of a copy) to `target` resolves inside the copy whatever links lie
    on its way: relative, its ".." all first and no more of them than the link's own folder is deep — the copy's
    folders are real ones, so leading ".." climb exactly that far — and then only names, each a real folder of the
    copy or a link kept by this same rule. A ".." after a name could climb from wherever a link there points."""
    if not target or target.startswith("/"):
        return False
    parts = [p for p in target.split("/") if p not in ("", ".")]
    up = 0
    while up < len(parts) and parts[up] == "..":
        up += 1
    return ".." not in parts[up:] and up <= path.count("/")


def copy_beneath(root: Path, dest: Path, skip=lambda rel: False, rel: str = "", links: bool = False,
                 budget: Budget | None = None, check=None) -> int:
    """The folders and plain files below root/rel copied to the new folder dest (mode and times kept), read through
    walk_beneath (nothing followed, inside the budget: SHAFT_COPY_MAX_GB in all by default) and written through
    descriptors too: each folder of the copy is made and reopened through its parent's descriptor, each file created
    with O_EXCL and O_NOFOLLOW, so a folder of the copy swapped for a link while it is filled (a process the copied
    code left running) is refused, never written through. With `links`, a link that stays inside the copy
    (link_stays_inside) is copied as the link it is; any other link is left out. No link is ever read through.
    Returns the files copied; a failure leaves the partial copy for the caller to remove."""
    import shutil
    import stat
    budget = budget or Budget(total=int(COPY_MAX_GB * 2**30))
    walked = walk_beneath(root, rel, skip, links, budget, check)   # FileNotFoundError or UnsafePath before dest is made
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.mkdir(dest, 0o755)                                          # new: FileExistsError for a folder already there
    n, at, fd = 0, None, None
    try:
        for path, item in walked:
            parts = path.split("/")
            if tuple(parts[:-1]) != at:
                if fd is not None:
                    os.close(fd)
                fd = None
                fd, at = dir_beneath(dest, parts[:-1]), tuple(parts[:-1])
            if item is None:
                os.mkdir(parts[-1], 0o755, dir_fd=fd)
            elif isinstance(item, str):
                if link_stays_inside(path, item):
                    os.symlink(item, parts[-1], dir_fd=fd)
            else:
                st = os.fstat(item.fileno())
                out = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              stat.S_IMODE(st.st_mode) | 0o200, dir_fd=fd)
                with os.fdopen(out, "wb") as o:
                    shutil.copyfileobj(item, o)
                    os.fchmod(o.fileno(), stat.S_IMODE(st.st_mode))
                    os.utime(o.fileno(), ns=(st.st_atime_ns, st.st_mtime_ns))
                n += 1
    finally:
        if fd is not None:
            os.close(fd)
    return n


def safe_write(root: Path, rel: str, text: str, append: bool = False) -> Path:
    """Text written, or appended, to root/rel through descriptors (open_beneath), as safe_write_bytes does: a
    check of the path followed by an open by name let an instance swap a link in between and aim the write — an
    inbox delivery, a journal note — anywhere (Codex review B2, 2026-10-24)."""
    path = contained(root, *Path(rel).parts)       # the clear refusal for a link already there
    Path(root).mkdir(parents=True, exist_ok=True)  # the folder itself is the supervisor's choice
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    with os.fdopen(_open_file_beneath(root, Path(rel).parts, flags, make_dirs=True), "a" if append else "w") as f:
        f.write(text)
    return path


def safe_write_bytes(root: Path, rel: str, data: bytes, exclusive: bool = False) -> Path:
    """safe_write for a file's bytes (attachments, documents): every component opened without following a link
    (open_beneath), so nothing swapped in after the check can aim the write elsewhere."""
    path = contained(root, *Path(rel).parts)       # the clear refusal for a link already there
    Path(root).mkdir(parents=True, exist_ok=True)  # the folder itself is the supervisor's choice (an inbox, an instance)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)   # exclusive: FileExistsError
    with os.fdopen(_open_file_beneath(root, Path(rel).parts, flags, make_dirs=True), "wb") as f:
        f.write(data)
    return path


def safe_mkdir(root: Path, rel: str) -> Path:
    path = contained(root, *Path(rel).parts)
    Path(root).mkdir(parents=True, exist_ok=True)
    os.close(dir_beneath(root, Path(rel).parts, make=True))   # each folder made through its parent's descriptor
    return path


def journal_note(root: Path, title: str, body: str) -> None:
    """Supervisor's own minimal journal append (deliberately not the agent's code). A journal the instance swapped
    for a link (or whose folder it did) gets no note — never one written through the link — and the log says so."""
    try:
        with mind_writes(root):          # an agent may be writing it, or a scrub rewriting it, beside this one
            safe_write(root, "memory/journal.md",
                       f"\n---\n## {datetime.now():%Y-%m-%d %H:%M} — {title}\n\n{body.strip()}\n", append=True)
    except UnsafePath as e:
        log(f"{Path(root).name}: journal note {title!r} NOT written: {e}")


def not_mind() -> list[str]:
    """A pathspec for the whole work tree except the mind paths (for reading the branch: log, show)."""
    return [".", *(f":(exclude,top){p}" for p in MIND_PATHS)]


def add_all_but_mind(root: Path, project: Path | None = None) -> None:
    """`git add -A` of everything git would add, except the mind paths and the supervisor's copy of the docs
    (DOCS_COPY), whatever .gitignore says. The files are listed first (an exclude pathspec makes `add` fail once the
    excluded folder is ignored), so no mind file is ever hashed into the project's repository either."""
    out = git_wt(root, "ls-files", "-z", "--others", "--exclude-standard", "--modified", "--deleted",
                 project=project).stdout
    paths = sorted({p for p in out.split("\0") if p and Path(p).parts[0] not in (*MIND_PATHS, DOCS_COPY)})
    if paths:
        git_wt(root, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", input="\0".join(paths),
               project=project)


def err_text(e: BaseException) -> str:
    """A failed command's stderr as text, whether it ran in text mode (str) or not (bytes): calling .decode() on a
    str raised AttributeError in place of the reason (Codex on 9bd175e)."""
    err = getattr(e, "stderr", None) or ""
    return (err.decode(errors="replace") if isinstance(err, bytes) else str(err)).strip()


def _commit_gated(name: str, root: Path, project: Path | None, msg: str, others: list[str], code: list[str],
                  gated: dict, who: tuple[str, str] | None = None, parents: tuple[str, ...] = (),
                  from_index: bool = False) -> list[str]:
    """Commit `code` paths with exactly the bytes in `gated` (what the gate checked; a path missing there is deleted)
    and `others` as the working tree has them, on top of HEAD, through a separate index: the bytes go into the
    object store (hash-object -w) and the index (update-index --cacheinfo, --force-remove), and nothing is read
    from the working tree for code. `git add` read it at the moment of the commit, so a write after the gate's
    snapshot was what got committed, and committed code is approved code (the coordinator on 8c84f11). `who`: the
    author (name, email), the instance's own by default; `parents`: more parents after HEAD (a merge); `from_index`:
    start from the worktree's index as staged (a merge being built), not from HEAD. Returns the
    paths the commit changed; the real index is brought to it for them."""
    import stat
    import tempfile
    fd, index = tempfile.mkstemp(prefix="shaft-index-")
    os.close(fd)
    os.unlink(index)                                    # git makes it
    env = {"GIT_INDEX_FILE": index}

    def wt(*a, **k):
        return git_wt(root, *a, project=project, **k)
    try:
        head = wt("rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip()
        if from_index:
            import shutil
            shutil.copyfile(wt("rev-parse", "--path-format=absolute", "--git-path", "index").stdout.strip(), index)
        elif head:
            wt("read-tree", head, env=env)
        else:
            wt("read-tree", "--empty", env=env)
        if others:
            wt("add", "-A", "--", *others, env=env)
        modes = {}   # each file's mode as staged (a birth: the parent it was taken from), else as committed
        listing = (wt("ls-files", "-s", "-z", "--", *code, env=env) if from_index
                   else wt("ls-tree", "-z", head, "--", *code) if head else None) if code else None
        for entry in (listing.stdout.split("\0") if listing else []):
            meta, _, path = entry.partition("\t")
            if path:
                modes[path] = meta.split()[0]
        for path in code:
            data = gated.get(path)
            if isinstance(data, bytes):
                oid = wt("hash-object", "-w", "--stdin", input=data, text=False).stdout.decode().strip()
                mode = modes.get(path)
                if mode not in ("100644", "100755"):
                    try:
                        mode = "100755" if os.lstat(root / path).st_mode & stat.S_IXUSR else "100644"
                    except OSError:
                        mode = "100644"
                wt("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}", env=env)
            else:
                wt("update-index", "--force-remove", "--", path, env=env)
        tree = wt("write-tree", env=env).stdout.strip()
    finally:
        try:
            os.unlink(index)
        except FileNotFoundError:
            pass
    if head and not parents and tree == wt("rev-parse", f"{head}^{{tree}}").stdout.strip():
        return []
    author, email = who or (f"SHAFT/{name}", f"{name}@shaft.localhost")
    commit = wt("-c", f"user.name={author}", "-c", f"user.email={email}", "commit-tree", tree,
                *(["-p", head] if head else []), *[a for p in parents for a in ("-p", p)], "-m", msg).stdout.strip()
    wt("update-ref", "-m", msg.splitlines()[0], "HEAD", commit, *([head] if head else []))
    changed = [p for p in wt("diff-tree", "-r", "--name-only", "-z", "--no-commit-id", "--root", *([head] if head
                                                                                                    else []),
                             commit).stdout.split("\0") if p]
    def entries(listing: str, field: int) -> dict[str, str]:   # the object id: "mode oid stage" or "mode type oid"
        out = {}
        for entry in listing.split("\0"):
            meta, _, path = entry.partition("\t")
            if path:
                out[path] = meta.split()[field]
        return out
    if changed:
        staged = entries(wt("ls-files", "-s", "-z", "--", *changed).stdout, 1)
        was = entries(wt("ls-tree", "-r", "-z", head, "--", *changed).stdout, 2) if head else {}
        now = entries(wt("ls-tree", "-r", "-z", commit, "--", *changed).stdout, 2)
        theirs = [p for p in changed if p in staged and staged[p] not in (was.get(p), now.get(p))]
        if theirs:   # staged by someone else (the operator): their index entry stays; the commit holds the gated bytes
            log(f"{name}: {', '.join(theirs)} staged by someone else — left staged as they were; committed as checked")
        if (ours := [p for p in changed if p not in theirs]):
            wt("reset", "-q", "--", *ours, check=False)   # the real index: these paths as just committed
    return changed


def changed_vs_head(root: Path, project: Path | None = None) -> list[str]:
    """Every path whose content differs from the worktree's HEAD — tracked (staged or not) and untracked, not
    ignored — but the mind paths and the supervisor's copy of the docs (DOCS_COPY)."""
    def names(*a):
        return [os.fsdecode(e) for e in git_wt(root, *a, project=project, text=False).stdout.split(b"\0") if e]
    head = git_wt(root, "rev-parse", "--verify", "-q", "HEAD", project=project, check=False).stdout.strip()
    paths = set(names("ls-files", "-z", "--others", "--exclude-standard"))
    if head:
        paths |= set(names("diff", "--name-only", "-z", "--no-renames", head))
    return sorted(p for p in paths if Path(p).parts[0] not in (*MIND_PATHS, DOCS_COPY))


def commit_state(name: str, kind: str, kept_code: list[str], root: Path | None = None,
                 project: Path | None = None, note: str = "", gated: dict | None = None, last_look=None) -> bool:
    """Commit the instance's mind to its mind store, then its skills and the code changes that passed the gate
    to its branch — the same message on both sides. A mind path is never staged on the branch, whatever its
    .gitignore says.

    Only files git actually staged are named in the branch commit: an empty directory (skills/ on a young
    instance) is unknown to git and would fail as a pathspec. Returns False — after logging git's own error —
    if either commit failed; the mind is committed first, so a failure there leaves the branch untouched too.
    `last_look`: called with the mind's write lock held, right before the mind is committed.
    `gated` (the gate's snapshot): kept code paths are committed with those bytes, never the working tree's
    (_commit_gated).
    """
    from . import mind
    root = root or INSTANCES / name
    wt = lambda *a, check=True, input=None: git_wt(root, *a, check=check, project=project, input=input)  # noqa: E731
    msg = f"{name}: {kind} {datetime.now():%Y-%m-%d %H:%M}"
    try:
        if kept_code:   # git refuses to add an ignored path, and one such path fails the whole commit
            ignored = set(wt("check-ignore", "--stdin", check=False, input="\n".join(kept_code)).stdout.split())
            kept_code = [p for p in kept_code if p not in ignored and Path(p).parts[0] not in MIND_PATHS]
        if kept_code:
            msg += "\n\nCode changes made by the instance (tests passed):\n" + "\n".join(f"- {p}" for p in kept_code)
        if note:
            msg += "\n\n" + note
        with timed_phase("mind commit"), mind_writes(root):
            if last_look is not None:
                last_look()
            minded = mind.commit(name, msg, root, project)
        try:      # the supervisor's own copy of the commitments ledger
            from . import ledger_mirror
            with timed_phase("ledger copy"):
                ledger_mirror.sync(name, root, project)
        except Exception as e:
            try:
                log(f"{name}: ledger copy not updated: {type(e).__name__}: {e}")
            except Exception:
                pass      # not even the log line: the commit still goes on
        from .gate import CODE_PATHS
        code = [p for p in kept_code if Path(p).parts[0] in CODE_PATHS] if gated is not None else []
        paths = [p for p in SKILL_PATHS if (root / p).exists()] + [p for p in kept_code if p not in code]
        staged = []
        if gated is not None:                    # committed by _commit_gated itself: never `commit -- paths`, which
            staged = _commit_gated(name, root, project, msg, paths, code, gated)   # re-reads the working tree
        elif paths:
            wt("add", "-A", "--", *paths)
            staged = wt("diff", "--cached", "--name-only", "-z", "--", *paths).stdout.split("\0")
            staged = [p for p in staged if p and Path(p).parts[0] not in MIND_PATHS]
            if staged:
                wt("-c", f"user.name=SHAFT/{name}", "-c", f"user.email={name}@shaft.localhost",
                   "commit", "-q", "-m", msg, "--", *staged)
    except (subprocess.CalledProcessError, mind.MindError) as e:
        detail = (getattr(e, "stderr", None) or getattr(e, "stdout", None) or str(e)).strip()
        log(f"{name}: COMMIT FAILED after {kind}: {detail}")
        print(f"{name}: could not commit its state after {kind} — files are on disk, uncommitted.\n"
              f"git said: {detail}", file=sys.stderr)
        return False
    if minded or staged:
        log(f"{name}: committed {kind}: " + ", ".join(
            [*(["the mind in its mind store"] if minded else []), *([f"{len(staged)} files on instance/{name}"]
                                                                   if staged else [])]))
    return True

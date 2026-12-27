"""Codex app-server backend for the shared retained plan channel."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import contextlib
import fcntl
import sqlite3
import subprocess
import tempfile
from threading import Lock
import time
from typing import Callable

from . import core, planchannel, sandbox
from .core import SUP_DIR, channel_fallback, knob, on_off, positive_int


def serves(model: str | None) -> bool:
    return isinstance(model, str) and model.startswith("codex/") and bool(model[6:])


def _models(value: str) -> list[str]:
    names = [s.strip() for s in value.split(",") if s.strip()]
    if not all(serves(s) for s in names):
        raise ValueError("must name codex/ models separated by commas")
    return names


def _percent(value: str) -> int:
    n = int(value)
    if not 0 <= n <= 100:
        raise ValueError("must be between 0 and 100")
    return n


HOME, _ = knob("SHAFT_CODEX_HOME", str(SUP_DIR / "codex-home"), Path,
    "private Codex configuration and login directory", group="Codex", services=("runs", "api"))
BIN_SETTING, _ = knob("SHAFT_CODEX_BIN", "", str,
    "Codex CLI executable override (empty: find automatically)", group="Codex", services=("runs", "api"))
MODELS, _ = knob("SHAFT_CODEX_MODELS", "", _models,
    "only these of the models Codex lists, comma separated; empty: every model Codex lists", group="Codex", services=("runs", "api"))
WEEKLY_PCT, _ = knob("SHAFT_CODEX_WEEKLY_PCT", "85", _percent,
    "stop Codex calls at this percentage of the weekly allowance, except replies to the operator (up to 100%)", group="Codex", services=("runs", "api"))
FALLBACK_MODEL, _ = knob("SHAFT_CODEX_FALLBACK_MODEL", "openrouter/deepseek/deepseek-v4.1-flash", channel_fallback,
    "cloud model used for the run after a Codex failure (claude-…, openrouter/… or a priced custom/…), or none: the "
    "failure ends the run", group="Codex", services=("runs", "api"))
TIMEOUT_S, _ = knob("SHAFT_CODEX_TIMEOUT_S", "300", positive_int,
    "seconds Codex may take for one model step, then the step is asked once more on a new session; held tool calls "
    "are exempt. Two steps and the fallback must fit in the instance's LLM_TIMEOUT_S", group="Codex", services=("runs", "api"))
LOG_HOURS, _ = knob("SHAFT_CODEX_LOG_HOURS", "24", positive_int,
    "hours of Codex's own logs to keep", group="Codex", services=("runs", "api"))
VOICE_FAST, _ = knob("SHAFT_CODEX_VOICE_FAST", "on", on_off,
    "on: a live spoken conversation asks Codex for its faster tier, which counts double or more against the plan's "
    "allowance; off: it runs at the normal speed", group="Codex", services=("runs", "api"))
FEATURES = ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "view_image",
            "image_generation", "memories", "hooks", "tool_suggest", "goals", "browser_use",
            "browser_use_external", "browser_use_full_cdp_access", "computer_use", "in_app_browser",
            "browser_annotation_api", "guardian_approval")
LABEL = "Codex"
VENDOR = "openai"
SEES_IMAGES = True
# Codex's "Fast" tier (model/list serviceTiers: every plan model lists it as of 2026-12-26).
# It counts double or more against the plan's allowance, so only a live spoken conversation asks for it.
LIVE_VOICE_TIER = "priority"
STATE = planchannel.ProviderState("codex", LABEL)
APP_FOLDERS = (Path("/Applications"), Path.home() / "Applications")
SYSTEM_BIN_FOLDERS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
LOGIN_SHELL_TIMEOUT_S = 10
BIN_MISS_TTL_S = 60
BIN_NOT_FOUND = ("Codex is not installed on this Mac: install ChatGPT for Mac (Codex comes with it) or the Codex CLI "
                 "(`brew install codex` or `npm i -g @openai/codex`), or set SHAFT_CODEX_BIN.")
_bin_cache: tuple[tuple[str | None, str | None], float | None] | None = None
_bin_lock = Lock()


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _which(name: str, first: Path | None = None) -> str | None:
    if first is not None and (path := shutil.which(name, path=str(first))):
        return os.path.abspath(path)
    if path := shutil.which(name):
        return os.path.abspath(path)
    home = Path.home()
    nvm = []
    for folder in (home / ".nvm/versions/node").glob("*/bin"):
        match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)(.*)", folder.parent.name)
        version = (*map(int, match.groups()[:3]), not match[4]) if match else ()
        nvm.append((version, folder))
    folders = (*SYSTEM_BIN_FOLDERS, home / ".local/bin", home / ".npm-global/bin",
               home / ".volta/bin", home / ".bun/bin", *(path for _, path in sorted(nvm, reverse=True)))
    return shutil.which(name, path=os.pathsep.join(map(str, folders)))


def _find_bin() -> tuple[str | None, str | None]:
    global _bin_cache
    with _bin_lock:
        if _bin_cache is not None:
            result, expires_at = _bin_cache
            if expires_at is None or time.monotonic() < expires_at:
                return result
        result = _probe_bin()
        expires_at = time.monotonic() + BIN_MISS_TTL_S if result[0] is None else None
        _bin_cache = result, expires_at
        return result


def _probe_bin() -> tuple[str | None, str | None]:
    if BIN_SETTING:
        return BIN_SETTING, "setting"
    for folder in APP_FOLDERS:
        path = str(folder / "ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        if _executable(path):
            return path, "chatgpt-app"
    if path := _which("codex"):
        return path, "path"
    try:
        probe = subprocess.run([os.environ.get("SHELL") or "/bin/zsh", "-lc", "command -v codex"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace", timeout=LOGIN_SHELL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    lines = [line.strip() for line in probe.stdout.splitlines() if line.strip()]
    if probe.returncode == 0 and lines and os.path.isabs(lines[-1]) and _executable(lines[-1]):
        return lines[-1], "login-shell"
    return None, None


def find_bin() -> str | None:
    return _find_bin()[0]


def bin_source() -> str | None:
    return _find_bin()[1]


def bin_error(path: str | None) -> str | None:
    if path is None:
        return BIN_NOT_FOUND
    if not _executable(path):
        return f"no Codex CLI at {path} (SHAFT_CODEX_BIN)"
    return None


def _node_for(binary: str) -> str | None:
    try:
        with open(binary, "rb") as script:
            words = script.readline(256).split() if script.read(2) == b"#!" else []
    except OSError:
        return None
    if words[:2] == [b"/usr/bin/env", b"node"]:
        return _which("node", Path(binary).absolute().parent)
    if words and words[0].endswith(b"/node"):
        path = os.fsdecode(words[0])
        if os.path.isabs(path) and _executable(path):
            return path
    return None


def login_env(binary: str, home: Path) -> dict[str, str]:
    env = {**os.environ, "CODEX_HOME": str(home)}
    if node := _node_for(binary):
        env["PATH"] = _node_path(node)
    return env


def _node_path(node: str) -> str:
    return str(Path(node).parent) + os.pathsep + (os.environ.get("PATH") or "/usr/bin:/bin")

# Codex appends its own permissions/environment text that says the session is read-only, so instances skip writes without trying.
PROMPT_CONTEXT_FLAGS = ("include_permissions_instructions=false",
                        "include_environment_context=false",
                        "include_collaboration_mode_instructions=false")
# 2026-11-05: display/bookkeeping items have no external effect; dynamic tools
# are mediated separately by item/tool/call. Native actions still fail closed.
ALLOWED_ITEM_TYPES = frozenset({
    "agentMessage", "reasoning", "userMessage", "dynamicToolCall",
    "sleep", "contextCompaction", "plan", "functionCallOutput",
})


class CodexFailure(planchannel.ChannelFailure):
    pass


class _NoActiveTurn(CodexFailure):
    pass


class CodexClosed(CodexFailure, planchannel.ChannelClosed):
    pass


class CodexSecurity(CodexFailure, planchannel.ChannelSecurity):
    pass


def models(refresh: bool = True) -> list[str]:
    from . import effortcatalog
    listed = effortcatalog.listed("codex", _effort_listing, refresh=refresh)
    if listed is None:
        return list(MODELS)
    return ["codex/" + m for m in listed if not MODELS or "codex/" + m in MODELS]


# Keep the Codex-specific entry points for operators and existing integrations.
def rate_limit() -> dict | None:
    return STATE.rate_limit()


def outage() -> dict | None:
    return STATE.outage()


def report_failure(exc: CodexFailure, notify: Callable[[str, str], None]) -> None:
    STATE.report_failure(exc, notify)


def report_success(notify: Callable[[str, str], None]) -> None:
    STATE.report_success(notify)


def _prune_logs(home):
    """Best-effort retention, coordinated by one persistent stamp/lock inode."""
    logger = logging.getLogger(__name__)
    try:
        with (home / "logs-pruned.stamp").open("a+") as stamp:
            try:
                fcntl.flock(stamp, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            now = time.time()
            stat = os.fstat(stamp.fileno())
            if stat.st_size and now - stat.st_mtime < 600:
                return
            # Stamp attempts too, so a busy or changed database does not delay every start.
            stamp.seek(0)
            stamp.truncate()
            stamp.write("pruned\n")
            stamp.flush()
            os.utime(stamp.fileno(), (now, now))
            path = home / "logs_2.sqlite"
            if not path.is_file():
                logger.warning("Codex log retention: logs_2.sqlite is missing; skipped")
                return
            # mode=rw avoids creating a replacement if the file disappears after the check.
            with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                                   timeout=3, isolation_level=None)) as db:
                db.execute("PRAGMA secure_delete=ON")
                cutoff = now - LOG_HOURS * 3600
                while db.execute("DELETE FROM logs WHERE rowid IN "
                                 "(SELECT rowid FROM logs WHERE ts < ? LIMIT 1000)",
                                 (cutoff,)).rowcount:
                    pass
                if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    logger.warning("Codex log retention: wal_checkpoint(TRUNCATE) busy; skipped")
                    return
                free = db.execute("PRAGMA freelist_count").fetchone()[0]
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                size = db.execute("PRAGMA page_size").fetchone()[0]
                if free > pages / 4 and free * size > 8 * 1024 * 1024:
                    db.execute("VACUUM")
                    # In WAL mode VACUUM's rebuilt database also needs checkpointing.
                    if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                        logger.warning("Codex log retention: wal_checkpoint(TRUNCATE) busy; skipped")
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Codex log retention: %s", str(exc).replace("\n", " "))


def _limits(value: dict) -> bool:
    """Book a rate-limit report. The weekly window is the one the cap checks; every window reported (the 5-hour one
    too) is kept in rate["windows"] for the Usage pane. A report without the weekly window updates the windows it
    has, if a weekly one was seen before."""
    limits = (value.get("rateLimitsByLimitId") or {}).get("codex") or value.get("rateLimits") or {}
    windows = {}
    for key in ("primary", "secondary"):
        window = limits.get(key) or {}
        mins = window.get("windowDurationMins")
        if (type(mins) is int or (isinstance(mins, float) and mins.is_integer())) \
                and isinstance(window.get("usedPercent"), (int, float)):
            mins = int(mins)
            windows.setdefault(mins, {"used_percent": window["usedPercent"], "window_mins": mins,
                                      "resets_at": window.get("resetsAt")})
    weekly = windows.get(10080)
    previous = STATE.rate
    if windows and (weekly is not None or previous is not None):
        kept = {w["window_mins"]: w for w in (previous or {}).get("windows") or [] if isinstance(w, dict)}
        STATE.rate = {**(weekly or previous),
                      "windows": sorted({**kept, **windows}.values(), key=lambda w: w["window_mins"])}
    return weekly is not None


# The folder a Codex install reads as a whole: npm's package.json, or ChatGPT.app's codex-cli/ (codex-package.json),
# whose bin/codex only execs ../CodexCLI.app; with just bin/ readable, a ChatGPT.app in ~/Applications made every
# request fail ("error sending request for url").
PACKAGE_MARKERS = ("package.json", "codex-package.json")


def _seatbelt(argv: list[str], folder: Path, home: Path, auth: Path, node: str | None = None) -> list[str]:
    """Close the operator's home, shared disks and temp files to surviving native tools."""
    quote = json.dumps
    operator_home = Path.home().resolve()
    profile = ["(version 1)", "(allow default)", *sandbox._operator_places_closed(),
               f"(deny file-read* file-write* (subpath {quote(str(operator_home))}))"]
    for allowed in (home, folder):
        profile.append(f"(allow file-read* file-write* (subpath {quote(str(allowed))}))")
    profile.append(f"(allow file-read* file-write* (literal {quote(str(auth))}))")
    reads = []   # (scope, path) of the Codex install and its node, when they live in the operator's home
    binary = Path(os.path.realpath(argv[0])) if os.path.isabs(argv[0]) else None
    if binary is not None and operator_home in binary.parents:
        package = next((p for p in binary.parents if p != operator_home and p.is_relative_to(operator_home)
                        and any((p / marker).is_file() for marker in PACKAGE_MARKERS)), binary.parent)
        # An executable placed directly in ~ gets a literal allow, never a subpath allow on ~.
        reads.append(("literal", binary) if package == operator_home else ("subpath", package))
    if node:
        real_node = Path(os.path.realpath(node))
        if operator_home in real_node.parents:
            root = real_node.parent.parent if real_node.parent.name == "bin" else real_node.parent
            reads.append(("subpath", root) if root.is_relative_to(operator_home) and root != operator_home else (
                "literal", real_node))
    # Codex resolves its own path (to find codex-package.json and, from it, bin/codex-code-mode-host): that stats
    # every folder above the install. Without these, a ChatGPT.app in ~/Applications ran every dynamic tool call into
    # "failed to spawn code-mode host … host executable was not found". Metadata only, each folder literally.
    ancestors = sorted({p for allowed in (home, folder, auth, *(path for _, path in reads)) for p in allowed.parents})
    profile.append("(allow file-read-metadata " + " ".join(f"(literal {quote(str(p))})" for p in ancestors) + ")")
    profile += [f"(allow file-read* ({scope} {quote(str(path))}))" for scope, path in reads]
    path = folder / "seatbelt.sb"
    path.write_text("\n".join(profile) + "\n")
    return sandbox.wrap(path, argv)


class Channel(planchannel.Channel):
    prefix = "codex"
    label = LABEL
    _stream_text = True
    _carry_items = True
    failure = CodexFailure
    closed_error = CodexClosed
    effort_in_session = False   # Codex accepts effort per turn; keep the retained thread.

    @property
    def timeout_s(self):
        return TIMEOUT_S

    def _calls_ready(self, step, now):
        return (step.calls and now - step.last_call >= 0.15
                and (step.usage_received or now - step.last_call >= 1.0))

    def _check_rate(self):
        rate = STATE.rate
        reset = rate.get("resets_at") if rate is not None else None
        if type(reset) in (int, float) and time.time() >= reset:
            self._read_weekly_rate()
            rate = STATE.rate
        cap = self._weekly_cap(WEEKLY_PCT)
        if rate is not None and rate["used_percent"] >= cap:
            raise CodexFailure(planchannel.weekly_cap_reason(rate, cap, "ChatGPT", "SHAFT_CODEX_WEEKLY_PCT"))

    def _start(self, model, effort):
        self._start_server()
        self._read_weekly_rate()

    def _read_weekly_rate(self):
        if not _limits(self._request("account/rateLimits/read", {})):
            raise CodexFailure("Codex weekly rate limit unavailable")

    def _start_server(self):
        from .runner import RunRefused
        binary = find_bin()
        if error := bin_error(binary):
            raise CodexFailure(error)
        home = Path(HOME).expanduser().resolve()
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        home.chmod(0o700)
        (home / "config.toml").write_text("")
        auth = home / "auth.json"
        if not auth.is_file():
            raise CodexFailure(core.say("Codex login missing; run shaft codex login",
                                        "Codex is not signed in: sign in with ChatGPT on the Model step"))
        _prune_logs(home)
        self._folder = Path(tempfile.mkdtemp(prefix="shaft-codex-")).resolve()
        argv = [os.path.abspath(binary)]
        for feature in FEATURES:
            argv += ["--disable", feature]
        for flag in PROMPT_CONTEXT_FLAGS:
            argv += ["-c", flag]
        argv += ["-c", 'web_search="disabled"', "-c", "agents.enabled=false", "-c", "mcp_servers={}", "app-server"]
        env = {"HOME": str(Path.home()), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "TMPDIR": str(self._folder), "LANG": os.environ.get("LANG", "en_US.UTF-8"), "CODEX_HOME": str(home)}
        node = _node_for(binary)
        if node:
            env["PATH"] = _node_path(node)
        try:
            self._process = subprocess.Popen(_seatbelt(argv, self._folder, home, auth.resolve(), node),
                cwd=self._folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True)
        except (OSError, RunRefused) as exc:
            shutil.rmtree(self._folder)
            if isinstance(exc, RunRefused):
                from .runner import _refused
                _refused(self.broker_name, exc)
            raise CodexFailure(f"cannot start Codex: {exc}") from exc
        self._start_workers()
        self._request("initialize", {"clientInfo": {"name": "shaft", "version": "1"},
                                     "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})

    def _result(self, method, reply):
        if "error" in reply:
            error = reply["error"]
            detail = error.get("message", "unknown") if isinstance(error, dict) else "unknown"
            cls = (_NoActiveTurn if method == "turn/steer" and isinstance(detail, str)
                   and detail.lower().startswith("no active turn") else CodexFailure)
            raise self._failure("Codex JSON-RPC error: " + str(detail), cls)
        result = reply.get("result")
        if not isinstance(result, dict):
            raise self._failure("malformed Codex RPC result")
        key = {"thread/start": "thread", "turn/start": "turn"}.get(method)
        if key and (not isinstance(result.get(key), dict) or not isinstance(result[key].get("id"), str)):
            raise self._failure("malformed Codex RPC result")
        return result

    def _deny(self, message):
        method = message["method"]
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            result = {"decision": "decline"}
        elif method == "item/permissions/requestApproval":
            result = {"permissions": {}, "scope": "turn"}
        elif method in ("execCommandApproval", "applyPatchApproval"):
            result = {"decision": {"denied": {"rejection": "SHAFT denies native tools"}}}
        elif method == "mcpServer/elicitation/request":
            result = {"action": "decline"}
        else:
            self._send({"id": message["id"], "error": {"code": -32601, "message": "server request denied"}})
            return
        self._send({"id": message["id"], "result": result})
        if method != "mcpServer/elicitation/request":
            raise self._failure("Codex requested native command or file permissions", CodexSecurity)

    def _check_item(self, item):
        kind = item["type"]
        if kind in ALLOWED_ITEM_TYPES:
            return
        if kind == "mcpToolCall" and item.get("server") == "codex" and item.get("tool", "").startswith("list_mcp_"):
            return
        tool = item.get("tool")
        reason = "Codex native item forbidden: " + str(kind)
        if tool is not None:
            reason += "; tool: " + str(tool)
        raise self._failure(reason, CodexSecurity)

    def _dispatch(self, message):
        method, params = message["method"], message.get("params") or {}
        if "id" in message and method != "item/tool/call":
            self._deny(message)
            return
        if method == "account/rateLimits/updated":
            _limits(params)
            return
        if method in ("item/started", "item/completed"):
            self._check_item(params["item"])
        if method == "error":
            raise self._failure("Codex error: " + str((params.get("error") or {}).get("message", "unknown")))
        step = self._step
        if step is None or params.get("threadId") != self._session:
            return
        turn = (params.get("turn") or {}).get("id") or params.get("turnId")
        if step.turn is None and method != "turn/started":
            return
        if step.turn is not None and turn != step.turn:
            return
        if method == "turn/started":
            step.turn = turn
        elif method == "item/tool/call":
            if (not isinstance(params["arguments"], dict) or params.get("namespace") is not None
                    or params["tool"] not in self._tool_names):
                raise self._failure("invalid Codex dynamic tool call")
            if step.event.is_set():
                self._send({"id": message["id"], "result": {"success": False,
                    "contentItems": [{"type": "inputText", "text":
                        "not run: repeat this call after the other results arrive"}]}})
                self.stats["late_calls"] += 1
                self.log(f"Codex late tool call; late_calls={self.stats['late_calls']}")
                return
            step.calls.append({"id": params["callId"], "type": "function", "function": {
                "name": params["tool"], "arguments": json.dumps(params["arguments"])}})
            step.pending.append((message["id"], params["callId"]))
            step.last_call = time.monotonic()
        elif method == "thread/tokenUsage/updated":
            last = params["tokenUsage"]["last"]
            step.usage_received = True
            step.usage["prompt_tokens"] += last["inputTokens"]
            step.usage["completion_tokens"] += last["outputTokens"]
            step.cached += last["cachedInputTokens"]
        elif method == "item/agentMessage/delta" and self._accepts_text(step):
            key = params["itemId"]
            delta = params["delta"]
            previous, _ = step.items.get(key, ("", None))
            step.items[key] = (previous + delta, None)
            self._append_text(step, delta)
        elif method == "item/completed" and params["item"]["type"] == "agentMessage" and self._accepts_text(step):
            item = params["item"]
            previous, completed = step.items.get(item["id"], ("", None))
            # The turn summary can repeat the final text, even when it disagrees.
            if item["text"] != completed:
                suffix = self._text_suffix(previous, item["text"])
                self._append_text(step, suffix)
                step.items[item["id"]] = (previous + suffix, item["text"])
        elif method == "turn/completed":
            step.turn_ended = True
            for item in params["turn"].get("items") or []:
                self._check_item(item)
                if item["type"] == "agentMessage":
                    self._dispatch({"method": "item/completed", "params": {
                        "threadId": self._session, "turnId": step.turn, "item": item}})
            if step.event.is_set():
                return
            if params["turn"]["status"] != "completed":
                step.error = self._failure("Codex turn " + params["turn"]["status"] + ": " +
                    str((params["turn"].get("error") or {}).get("message", "unknown")))
            self._finish(step, "stop")

    def _tier(self) -> dict:
        if not (self.live_voice and VOICE_FAST):
            return {}
        self.asked_fast = True
        return {"serviceTier": LIVE_VOICE_TIER}

    def _open_session(self, model, system, tools, effort):
        self._tool_names = {t["function"]["name"] for t in tools}
        params = {"baseInstructions": system, "ephemeral": True,
            "sandbox": "read-only", "approvalPolicy": "never", "approvalsReviewer": "user",
            "cwd": str(self._folder), "model": model[6:], "allowProviderModelFallback": False,
            "dynamicTools": [{"type": "function", "name": t["function"]["name"], "description": t["function"].get("description", ""),
                              "inputSchema": t["function"].get("parameters", {"type": "object"})} for t in tools],
            **self._tier()}
        result = self._request("thread/start", params)
        return result["thread"]["id"]

    def _start_turn(self, text, images, effort):
        params = {"threadId": self._session, "input": self._input(text, images), "approvalPolicy": "never", **self._tier()}
        if effort:
            params["effort"] = effort
        return self._request("turn/start", params)["turn"]["id"]

    @staticmethod
    def _input(text, images):
        return [{"type": "text", "text": text}, *({"type": "image", "url": url} for url in images)]

    def _answer_calls(self, pending, results, text, images):
        for ident, call in pending:
            self._send({"id": ident, "result": {"success": call in results, "contentItems": [
                {"type": "inputText", "text": results.get(call, "not run")}]}})
        if text or images:   # tool results reach the code host; a steer reaches the model
            try:
                self._request("turn/steer", {"threadId": self._session,
                    "expectedTurnId": self._step.turn, "input": self._input(text or "[message]", images)})
            except _NoActiveTurn:
                return False
        return True

    goes_on_after_stop = True    # probed 2026-12-27: the next turn of an interrupted thread keeps what was read

    def _cancel_turn(self, turn):
        self._request("turn/interrupt", {"threadId": self._session, "turnId": turn})


# -- signing in without a terminal (`shaft codex login --json`, the Mac app's Model step) ------------------------------
# `codex login --device-auth` prints a page to open and a one-time code to enter there, then polls until the operator
# has entered it; it opens no browser itself and needs no terminal. The app opens the page and shows the code.
LOGIN_TIMEOUT_S = 600
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_LINK = re.compile(r"https?://[^\s<>\"'`]+")
_CODE = re.compile(r"[A-Z0-9]{4,}(?:-[A-Z0-9]{4,})+")
_LINK_INVITATION = re.compile(r"\b(?:open|visit|go\s+to|browser)\b", re.IGNORECASE)
_LINK_DIAGNOSTIC = re.compile(r"\b(?:error|failed|warning)\b", re.IGNORECASE)
_INLINE_CODE = re.compile(rf"(?<![\w-]){_CODE.pattern}(?![\w-])")
# The sign-in page is OpenAI's: a link to any other host (a status page in a diagnostic, say) is never opened.
_PAGE_HOST = re.compile(r"https://(?:[a-z0-9-]+\.)*(?:openai\.com|chatgpt\.com)(?:[/:?#]|$)", re.IGNORECASE)
SAY_ROWS = 200


class LoginStopped(Exception):
    """SIGTERM or SIGHUP reached the sign-in: whoever started it (the app's Cancel) wants it gone."""


def _plain(line: str) -> str:
    return _ANSI.sub("", line).strip()


def _stop_login(proc: subprocess.Popen) -> None:
    """The CLI and anything it started (its own process group) end now: SIGTERM, then SIGKILL after 5 s."""
    if proc.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


def device_login(home: Path, emit: Callable[[dict], None], timeout: float | None = None) -> tuple[bool, str]:
    """Run `codex login --device-auth` with CODEX_HOME=home and stdin closed. Emit `{"codex": …}` with the absolute
    executable path before launch, then `{"url": …}` and `{"code": …}` once each as they arrive. Relay other nonempty
    lines from either stream as `{"say": …}` after stripping ANSI (up to 200 lines of 300 characters, never repeating the page or the code). Return (True, "")
    after exit 0 with auth.json in `home`, or (False, the error). A timeout, SIGTERM/SIGHUP or the parent's exit stops Codex."""
    binary = find_bin()
    if error := bin_error(binary):
        return False, error
    import queue
    import threading
    limit = LOGIN_TIMEOUT_S if timeout is None else timeout
    lines: queue.Queue = queue.Queue()
    handlers = {}
    if threading.current_thread() is threading.main_thread():
        def stop(signum, frame):
            raise LoginStopped(signal.Signals(signum).name)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            handlers[sig] = signal.signal(sig, stop)
    parent = os.getppid()
    proc = None
    readers: list = []
    try:
        executable = os.path.abspath(binary)
        emit({"codex": executable})
        proc = subprocess.Popen([executable, "login", "--device-auth"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env={**login_env(binary, home), "NO_COLOR": "1"},
                                start_new_session=True)

        def read(name, stream):
            with contextlib.suppress(ValueError, OSError):      # closed under it once the sign-in is over
                for raw in iter(stream.readline, b""):
                    lines.put((name, raw.decode("utf-8", "replace")))
            lines.put((name, None))
        for name, stream in (("out", proc.stdout), ("err", proc.stderr)):
            readers.append(threading.Thread(target=read, args=(name, stream), daemon=True))
            readers[-1].start()
        deadline, open_streams, exited = time.monotonic() + limit, 2, None
        url = code = None
        expect_url = expect_code = None                # the stream whose prompt announced a link, a code
        # what each stream printed besides the page and the code, and where the code was on the stream that printed it
        # (only one stream's order is known: the two are read apart)
        said: dict[str, list[str]] = {"out": [], "err": []}
        relayed = 0
        code_at: tuple[str, int] | None = None
        def over() -> str:
            """Why the sign-in must end now, whatever Codex is doing: '' while it may go on."""
            if time.monotonic() > deadline:
                return (f"Codex sign-in timed out after {round(limit / 60) or 1} min: the code was not entered in time. "
                        "Sign in again for a new code.")
            return "the app that started this sign-in quit" if os.getppid() != parent else ""

        while open_streams:
            if why := over():
                return False, why
            if proc.poll() is not None:
                exited = exited or time.monotonic()
                if time.monotonic() - exited > 2:      # something it started keeps its output open: it is done
                    break
            try:
                name, line = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                open_streams -= 1
                continue
            text = _plain(line)
            if not text:
                continue
            # Ignore URLs when looking for invitation words, diagnostics, or an inline code.
            found = _LINK.search(text)
            prose = _LINK.sub(" ", text) if found else text
            is_page = (url is None and found and _PAGE_HOST.match(found.group(0)) and not _LINK_DIAGNOSTIC.search(prose)
                       and (expect_url == name or _LINK.fullmatch(text) or _LINK_INVITATION.search(prose)))
            if is_page:
                url = found.group(0).rstrip(".,;:)")
                emit({"url": url})
            if code is None:
                candidate = _CODE.fullmatch(text)
                if candidate is None and expect_code == name:
                    candidate = re.fullmatch(r"[A-Za-z0-9-]{4,32}", text)
                # inline only where it is asked for ("Enter this one-time code: ABCD-1234"), never an id in prose
                if candidate is None and re.search(r"\benter\b.*\bcode\b", prose, re.IGNORECASE):
                    candidate = _INLINE_CODE.search(prose)
                if candidate is not None:
                    code, code_at = candidate.group(0), (name, len(said[name]))
                    emit({"code": code})
                    continue
            if is_page:
                continue
            low = text.lower()
            if "open this link" in low:
                expect_url = name
            expect_code = name if "one-time code" in low else None if expect_code == name else expect_code
            said[name].append(text)
            if relayed < SAY_ROWS and not any(v and v in text for v in (url, code)):
                emit({"say": text[:300]})
                relayed += 1
        # Its output closed, but Codex may still run (and log in later): it stays under the same limits until it exits.
        while (status := proc.poll()) is None:
            if why := over():
                return False, why
            time.sleep(0.1)
        if status == 0 and (home / "auth.json").is_file():
            return True, ""
        def told(stream):          # its own words: on the stream with the prompt, only what came after the code
            rows = said[stream][code_at[1]:] if code_at and code_at[0] == stream else said[stream]
            return [r for r in rows if not r.startswith("Continue only if you started this login")]
        words = told("err") or told("out")
        return False, (" ".join(words) or f"codex login --device-auth exited with status {status}"
                       + ("" if status else f", leaving no login in {home}"))
    except OSError as e:
        return False, f"could not run {binary}: {e}"
    finally:
        if proc is not None:
            _stop_login(proc)
            for reader in readers:
                reader.join(1)
            for stream in (proc.stdout, proc.stderr):
                stream.close()
        for sig, previous in handlers.items():
            signal.signal(sig, previous)


class _CatalogChannel(Channel):
    @property
    def timeout_s(self):
        return max(0, self.deadline - time.monotonic())


def _effort_listing() -> dict:
    from . import effortcatalog
    if not (Path(HOME).expanduser() / "auth.json").is_file():
        raise CodexFailure(core.say("Codex login missing; run shaft codex login",
                                    "Codex is not signed in: sign in with ChatGPT on the Model step"))
    channel = _CatalogChannel("effort-catalog", "effort-catalog", lambda message: None)
    channel.deadline = time.monotonic() + 15  # leave time for process cleanup within 20 seconds
    try:
        channel._start_server()
        models, cursor, seen = {}, None, set()
        while True:
            params = {"includeHidden": True}
            if cursor is not None:
                params["cursor"] = cursor
            result = channel._request("model/list", params)
            for item in result["data"]:
                models[item["model"]] = effortcatalog.entry(
                    [e["reasoningEffort"] for e in item["supportedReasoningEfforts"]],
                    item.get("defaultReasoningEffort"), hidden=item.get("hidden", False))
            cursor = result.get("nextCursor")
            if cursor is None:
                return models
            if cursor in seen:
                raise ValueError("repeated Codex model/list cursor")
            seen.add(cursor)
    finally:
        channel.close()


def efforts(model: str) -> tuple[tuple[str, ...], str | None] | None:
    from . import effortcatalog
    return effortcatalog.lookup("codex", model[6:], _effort_listing) if serves(model) else None

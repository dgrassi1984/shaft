"""OpenAI-compatible API for the instances — chat with them from any client on your tailnet.

  GET  /v1/models              each instance is a "model" (shaft, wisp, …)
  POST /v1/chat/completions    stream or not; the instance answers as itself, with its tools; X-Shaft-Request-Id
                               (non-streamed): asked again, the same answer, not run again (Answered)
  POST /v1/chat/interject      a message for the conversation whose reply is still running: the instance reads it at
                               its next step and its reply covers it (202), or 409 when no reply is running
  POST /v1/chat/warm           prepare an idle conversation's voice or typed process with its system messages
  POST /v1/chat/end            the conversation is over: write-up requested (202), 404 if none is open, 409 while it replies
  POST /v1/inbox/<instance>    the doorbell: drop a message in its inbox (read at its next wake), and
                               optionally wake it now — for scripts, a phone shortcut, CI on the tailnet

Each request is a normal sandboxed run (broker, run lock, gate, commit); a streamed one may use a warm run (below). The client's conversation
is the dialogue; the instance's own identity and memory come first. A conversation (same instance,
same first user message — or, if the client sends X-Shaft-Conversation, that name: the web UI does) keeps one id, and
the channel the client names in X-Shaft-Channel (web, telegram; `api` when absent) — where a message the instance sends
the operator while it is open alerts them (channel.py); after IDLE_MINUTES (SHAFT_IDLE_MINUTES) without a message
(counted from when its last reply ended, never while one runs) it is closed and a journal write-up is
scheduled (the entry is written in the background, not before the 202). Tool activity and status are sent as `reasoning_content`, which "thinking"-aware clients
show and others ignore.

A message sent to /v1/chat/interject while that conversation's reply runs is appended to the agent's
.tmp/interject-<talk id>.jsonl; the agent takes it at its next step and says so (`heard`). The reply's JSON counts
them in `interjections_heard` (in the order sent): the client answers any others with its next request.

`"voice": true` in a chat or interject body: the operator spoke it. The agent's request (or the interjection's line)
carries it, and a voice request's stream also carries `shaft_event` chunks: the step's text as it is written (`draft`),
whether it was the answer (`step_end`), status and tool events (_chat; docs/web-and-api.md).
Typed streams carry status events too.
Streamed speech and typed web chat have separate warm processes (VoiceSessions, runner.Warm). Each stays up
between turns, so its model session and memory stay warm; it holds the instance only while a turn runs, and ends after
SHAFT_VOICE_SESSION_IDLE_S or SHAFT_TYPED_SESSION_IDLE_S without one, with its conversation, or when its instance is paused, updated or deleted.

Security: the server listens on 127.0.0.1 only; `tailscale serve` exposes it to the tailnet (never
Funnel). Every request needs the bearer key SHAFT_API_KEY from .env AND a Tailscale-User-Login
header (set by `tailscale serve`) in SHAFT_API_LOGINS. `shaft api on --local` (no Tailscale) exposes nothing: it adds
LOCAL_LOGIN to SHAFT_API_LOGINS, the login the Mac app's devices paired with `shaft web pair --local` act as.

The inbox doorbell has its own, narrower key, SHAFT_INBOX_KEY (`shaft api inbox-key`): it can only drop a
message, never chat with or drive an instance, and it needs no tailnet login (a script on this Mac, a tagged CI
node or a phone shortcut has none) — the server is still reachable only from this Mac and the tailnet. The chat
key with an allowed login works too. Each message is marked as outside content (messages.deliver_external) and
rate-limited per instance: SHAFT_INBOX_PER_HOUR messages, SHAFT_INBOX_WAKES_PER_HOUR wakes.
"""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import subprocess
import os
import queue
import re
import secrets
import select
import signal
import socket
import sys
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import unquote
from http.server import BaseHTTPRequestHandler

from . import alongside, core, localmodel, surface as screens
from .core import (jsonl_lines, API_TALKS as TALKS, IDLE_MINUTES, SUP_DIR, UnsafePath, instance_names, instance_root, knob, log,
                   paused, port, safe_write, secrets_env, set_secret_env, unlink_beneath, whole)
from .httpserver import LocalServer
from . import runner
from .runner import (MEASURING, PAUSABLE, REFUSED, Reply, Warm, busy_with, request_yield, run_agent, spawn_recover,
                     stop_runs_on_signal)

PORT, _ = knob(
    "SHAFT_API_PORT", "8781", port, "the API's local port (OpenAI-compatible; the web UI and Telegram chat through it)",
    group="Ports and paths", services=("api", "web", "telegram"), web=False)
INBOX_PER_HOUR, _ = knob(
    "SHAFT_INBOX_PER_HOUR", "30", whole, "messages per hour the API's inbox (doorbell) accepts for one instance",
    group="Inbox and benchmarks", services=("api",))
INBOX_WAKES_PER_HOUR, _ = knob(
    "SHAFT_INBOX_WAKES_PER_HOUR", "4", whole, "wakes per hour inbox messages may start for one instance",
    group="Inbox and benchmarks", services=("api",))
VOICE_SESSION_IDLE_S, _ = knob(
    "SHAFT_VOICE_SESSION_IDLE_S", "300", whole, "seconds a voice conversation keeps its instance's process up between "
    "spoken turns (its model session and memory stay warm); 0: none, every spoken turn starts its own process",
    group="Runs and conversations", services=("api",))
TYPED_SESSION_IDLE_S, _ = knob(
    "SHAFT_TYPED_SESSION_IDLE_S", "300", whole, "seconds to keep a process between streamed typed web replies "
    "(one per instance, three in all; past 90 only the last used, while the Mac has memory to spare); 0: every typed "
    "reply starts its own process",
    group="Runs and conversations", services=("api",))
TYPED_SESSION_TIGHT_S = 90       # what a typed process waits at most when memory is short, or another was used since
PREPARE_TYPED, _ = knob(
    "SHAFT_PREPARE_TYPED", "on", core.on_off, "prepare a typed session while the operator writes in the apps",
    group="Runs and conversations", services=("api",))
PREPARE_BESIDE, _ = knob(
    "SHAFT_PREPARE_BESIDE_CYCLE", "off", core.on_off, "prepare a typed session also while a cycle of the instance runs, where "
    "SHAFT_CYCLES_WHILE_TYPING lets the cycle go on beside a typed reply and the Mac has memory to spare; off: a message "
    "written during a cycle starts its process when it is sent", group="Runs and conversations", services=("api",))
PREPARE_ROOM_GB, _ = knob(
    "SHAFT_PREPARE_ROOM_GB", "6", whole, "gigabytes this Mac must have to spare to prepare a typed session beside a cycle "
    "(SHAFT_PREPARE_BESIDE_CYCLE): about what the two may still grow by. Under half of it, or when macOS says memory is "
    "short, one no reply has used yet is ended", group="Runs and conversations", services=("api",))
PREPARE_BESIDE_WAIT_S = 3        # a cycle lets the instance go within a poll or two, or is at a step that cannot
CYCLES_BESIDE_TYPED, _ = knob(
    "SHAFT_CYCLES_WHILE_TYPING", "on", core.on_off, "an instance's cycle also goes on beside a typed reply in the apps and "
    "web chat, where SHAFT_CYCLES_WHILE_TALKING lets it; off: it pauses for the reply, unless the operator also talks with "
    "the instance", group="Runs and conversations",
    services=("api",))
LIVE_TEXT, _ = knob(
    "SHAFT_LIVE_TEXT", "on", core.on_off, "show a typed reply in the apps and web chat while the model writes it",
    group="Runs and conversations", services=("api",))
COWORK_SESSION_IDLE_S, _ = knob(
    "SHAFT_COWORK_SESSION_IDLE_S", "1800", whole, "seconds a Co-work conversation (the Mac's always-listening mode) "
    "keeps its instance's process up between requests, which come minutes apart; capped by SHAFT_IDLE_MINUTES",
    group="Runs and conversations", services=("api",))
TALK_HOLD_S, _ = knob(
    "SHAFT_TALK_HOLD_S", "120", whole, "seconds an instance's cycles wait after the last sign of a conversation the "
    "operator is having with it aloud (Talk), and no longer go on beside it (SHAFT_CYCLES_WHILE_TALKING); 0: only its "
    "replies count as the conversation",
    group="Runs and conversations", services=("api",))
COWORK_HOLD_S = 30        # a Co-work request being spoken: until it is sent, or given up
DOORBELL_LOG = "doorbell.jsonl"
CONVERSATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # X-Shaft-Conversation: a client's own name for a conversation
CLIENT_CHANNELS = ("web", "telegram")    # X-Shaft-Channel: where the operator is talking (channel.py routes alerts there)
# The rule of _chat below, told to the instance with every request (a system message: the instance's talk.py puts the
# app's rules in its system prompt, whatever its own prompts say). Untold, instances wrote the answer beside a tool call
# and ended with "Stored." or "." — all the operator got (shaft and wisp, 2026-10-18..22).
LAST_STEP_NOTE = ("[SHAFT, about how your reply is delivered — not the app] Only your last message, the one that calls "
                  "no tool, reaches the operator. Text you write in a message that also calls a tool is never shown "
                  "to them: it is kept as your working notes. So put your whole answer in that last message, even "
                  "the parts you already wrote before a tool call; never end with only \"Done\", \"Stored\" or \".\" "
                  "when the answer is above it.")       # one line per accepted message: when, instance, source, wake outcome
# A spoken turn (#542): what is written before a tool call is read aloud too, then the last message ("may be": the watch
# and Android say only the last one, and Co-work what its tag says). LAST_STEP_NOTE told the instance that nobody gets that
# text and to put it all in the last message again, against its own VOICE_NOTE: he heard the greeting and the opening
# twice. The chat still keeps the last message alone, so that one stays whole.
VOICE_STEP_NOTE = ("[SHAFT, about how your reply is delivered — not the app] The operator spoke to you. What you write in a "
                   "message that also calls a tool may be read aloud to him at once, before your last message, the one "
                   "that calls no tool. The chat keeps only the last one. So write the last message as the next thing "
                   "you say to someone who has just heard the rest: if you greeted him before the tool call, do not "
                   "greet him again, and say nothing again about what you were going to check or do. It must still "
                   "make sense read alone in the chat, so it holds the whole answer: a fact you already gave before a "
                   "tool call goes in it once more, in a few words. If what you found changes something you said "
                   "before, say plainly that you correct it. Never end with only \"Done\", \"Stored\" or \".\" when "
                   "the answer is above it.")
END_TALK_NOTE = ("When this conversation aloud is over, you can close it, so that he does not have to touch anything. "
                 "Judge it from the whole context: he takes his leave of you, as in \"all right, bye, good night\", and "
                 "nothing is left open between you. Then say a short goodbye in your last message and write [end talk] "
                 "at its very end. The app plays your goodbye, then closes the conversation and lets the microphone go, "
                 "unless he speaks again first. If he asks for something and says goodbye in the same breath, do it, "
                 "tell him, then close. Do not write the mark for a goodbye he quotes or tells you about, for a thank "
                 "you or an ok in the middle of things, after a question of yours, or while you still owe him an answer; "
                 "when unsure, leave it out. He neither sees nor hears the mark. Write it nowhere else.")
# The same rule where the operator sees the instance's working lines (INTERIM_CHANNELS: the apps and the web chat show
# them under the running reply, Telegram as one quiet message), for a typed turn: a spoken one has VOICE_STEP_NOTE and the
# instance's VOICE_NOTE, which asks for its opening sentence. As in voice mode, the instance says what it is about to do
# before its tools run, instead of minutes of "replying" with nothing in its own words.
INTERIM_CHANNELS = ("web", "telegram")
INTERIM_NOTE = ("[SHAFT, about how your reply is delivered — not the app] Only your last message, the one that calls "
                "no tool, is your answer. Text you write in a message that also calls a tool is shown to the operator "
                "only while you work, as a passing line, and folded away when your answer arrives. So when you need "
                "tools, first write one short, natural sentence in the operator's language saying what you are about "
                "to check or do, then call them; on a long task, another short sentence when you move on to a new "
                "stage, never one for every tool call. If you can answer at once, just answer. Put your whole answer "
                "in that last message, standing on its own without the passing lines; never end with only \"Done\", "
                "\"Stored\" or \".\" when the answer is above it.")


def allowed_logins() -> set[str]:
    raw = os.environ.get("SHAFT_API_LOGINS") or secrets_env().get("SHAFT_API_LOGINS", "")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


def _last_text(messages: list[dict]) -> str:
    """The text of the last message: a string, or the text parts of a content list."""
    content = messages[-1].get("content")
    return (content if isinstance(content, str) else "\n".join(
        p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")).strip()


def web_thread_of_talk(model: str, talk_id: str) -> str | None:
    """A web reply is registered here before its worker starts and before the relay receives its headers."""
    try:
        rows = json.loads(TALKS.read_text())
    except FileNotFoundError:
        return None
    return next((row.get("web_thread") for row in rows.values()
                 if row.get("talk_id") == talk_id and row.get("model") == model and not row.get("written")), None)


PARALLEL_REPLIES, _ = knob(
    "SHAFT_PARALLEL_REPLIES", "2", whole, "replies one instance writes at once, each in its own thread (a conversation "
    "or a chat thread); replies in the same thread always wait for each other. 1: one reply at a time, as before",
    group="Runs and conversations", services=("api",))


class ReplyQueue:
    """Tickets keep API replies in arrival order within a thread (one conversation: its talk id); replies to different
    threads run at once, up to PARALLEL_REPLIES an instance (2026-12-14: a question waited 37 minutes in a day for
    answers in other threads). Terminal conversations use the run lock alone."""

    def __init__(self, parallel: int | None = None):
        self.changed = threading.Condition()
        self.queues = {}
        self.running: dict[str, list] = {}       # model -> tickets past wait() and not left yet
        self.parallel = parallel

    def join(self, model: str, title: str, thread: str | None = None):
        ticket = (object(), title, thread)
        with self.changed:
            self.queues.setdefault(model, []).append(ticket)
        return ticket

    def _ahead(self, model, ticket):
        """The ticket this one waits for, or None when it may go: an earlier one of its thread, else the first running
        one when as many run as may (an earlier ticket of another thread waiting for its own thread never holds it)."""
        queue, running = self.queues[model], self.running.get(model, [])
        mine = queue.index(ticket)
        earlier = queue[:mine]
        if ticket[2] is None:                     # a reply that names no thread waits for every earlier one
            return earlier[0] if earlier else None
        same = [t for t in earlier if t[2] == ticket[2] or t[2] is None]
        if same:
            return same[0]
        limit = max(1, self.parallel if self.parallel is not None else PARALLEL_REPLIES)
        return running[0] if len(running) >= limit else None

    def wait(self, model, ticket, cancelled, status):
        with self.changed:
            previous = None
            while (ahead := self._ahead(model, ticket)) is not None:
                if cancelled.is_set():
                    return False
                title = ahead[1]
                phase = f"waiting: answering in «{title}»" if title else f"waiting: {model} is in another conversation"
                if phase != previous:
                    status({"type": "status", "phase": phase})
                    previous = phase
                self.changed.wait(0.1)
            if cancelled.is_set():
                return False
            self.running.setdefault(model, []).append(ticket)
            return True

    def leave(self, model, ticket):
        with self.changed:
            self.queues[model].remove(ticket)
            if not self.queues[model]:
                del self.queues[model]
            if ticket in self.running.get(model, []):
                self.running[model].remove(ticket)
                if not self.running[model]:
                    del self.running[model]
            self.changed.notify_all()


class Waits:
    """What one reply waited for before its agent started, and for how long, in order: logged once per reply
    ('ember: reply «Budget» waited 95s: another thread «Mail» 40s, measure since 14:02 50s, start-up 5s'), so a
    slow answer says whether another thread, a cycle pausing, a measurement or the start-up held it."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.parts: list[list] = []   # [label, seconds], consecutive equal labels merged
        self.cur: str | None = None
        self.since = self.t0

    def mark(self, label: str | None) -> None:
        """From now on the reply waits for `label` (None: for nothing in particular, the start-up)."""
        now = time.monotonic()
        if self.cur is not None and now > self.since:
            if self.parts and self.parts[-1][0] == self.cur:
                self.parts[-1][1] += now - self.since
            else:
                self.parts.append([self.cur, now - self.since])
        self.cur, self.since = label, now

    def line(self, model: str, title: str, outcome: str = "") -> str:
        self.mark(None)
        total = time.monotonic() - self.t0
        shown = ", ".join(f"{label} {s:.0f}s" for label, s in self.parts if s >= 0.5) or "nothing"
        where = f" «{title}»" if title else ""
        return f"{model}: reply{where} {outcome or 'started'} after waiting {total:.0f}s: {shown}"


REPLY_TIMINGS = "reply_timings.jsonl"   # one row per finished reply: where its time went (Timing)


# What the reply's first model call did with the plan's model session (planchannel._why_reopened): "kept" went on in
# the open one; any other word says why the model read the whole context again.
SESSIONS = ("kept", "new", "model", "prompt", "tools", "effort", "stopped", "ended", "history")


class Timing:
    """Where one reply's time went, from the agent's own events as the API receives them (2026-12-14: a reply took
    two minutes at the median and nobody could say whether the model, a tool or a queue held it). Phases, in order:
    waited (Waits: another thread, a cycle pausing, a measurement), start-up (the run lock, the code check, the
    launch), prompt (launch to the agent's `ready`: its standing context), memory (`ready` to its first model call:
    recall and corrections), model (each call's own seconds, with the time to its first token), tools (tool_start to
    tool_end, by name), finish (the answer to the end: its episode, the supervisor's checks and commit) and other (what
    none of those hold: the agent's steps between calls)."""

    def __init__(self, waits: Waits):
        self.waits = waits
        self.launched = self.ready = self.asked = self.answered = None
        self.process: str | None = None
        self.sent = waits.t0                                 # when the message came, before its records were written
        self.prepared_before_send = False
        self.writing: float | None = None
        self.worded: float | None = None                     # the reply's first text: what a listener hears first
        self.prepared: dict[str, float] = {}                 # the agent's own parts of `memory`
        self.lost: list[dict] = []                           # why the model session was given up (template talk._lost)
        self.calls: list[tuple[float, float | None]] = []   # (seconds, first_token_s) of each model call
        self.session: str | None = None                     # the first call's model session: SESSIONS
        self.session_why = ""                                # after a Stop: what kept that session from going on
        self.tools: dict[str, list[float]] = {}              # name -> seconds of each run
        self.running: dict[str, list[float]] = {}            # name -> start times of runs not ended yet

    def event(self, ev: dict, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        t = ev.get("type")
        if t in ("tool_start", "retry"):
            self.writing = None
        elif t == "content" and ev.get("text") and self.writing is None:
            self.writing = now
        if t == "status" and ev.get("phase") == "started" and self.launched is None:
            self.launched = now
        elif t == "ready" and self.ready is None:
            self.ready = now
        elif t == "status" and ev.get("phase") == "waiting for the model" and self.asked is None:
            self.asked = now
        elif t == "usage":
            if not self.calls and ev.get("session") in SESSIONS:
                self.session = ev["session"]
                why = ev.get("session_why")
                if isinstance(why, str) and re.fullmatch(r"[a-z_]{1,40}", why):
                    self.session_why = why
            try:
                seconds = max(0.0, float(ev.get("seconds") or 0))
                first = ev.get("first_token_s")
                self.calls.append((seconds, float(first) if first is not None else None))
            except (TypeError, ValueError):
                pass
        elif t == "tool_start":
            self.running.setdefault(str(ev.get("name")), []).append(now)
        elif t == "tool_end":
            starts = self.running.get(str(ev.get("name")))
            if starts:
                self.tools.setdefault(str(ev.get("name")), []).append(now - starts.pop(0))
        elif t == "content" and self.worded is None:
            self.worded = now
        elif t == "prepared":
            self.prepared = {k: round(float(v), 2) for k, v in ev.items()
                             if k in ("context_s", "recall_s", "corrections_s") and isinstance(v, (int, float))}
            self.lost = self._lost(ev.get("lost"))
        elif t == "turn_end" and self.answered is None:
            self.answered = now

    @staticmethod
    def _lost(value) -> list[dict]:
        """The agent's labels, held to short words and numbers: its code is its own, and this goes in a file."""
        if type(value) is not list:
            return []
        token = re.compile(r"[A-Za-z0-9_.-]{1,40}").fullmatch
        clean = []
        for entry in value:
            if type(entry) is not dict:
                continue
            fields = {}
            for k, v in entry.items():
                if type(k) is str and token(k) and (
                    type(v) is bool or type(v) is int and -10**7 <= v <= 10**7 or type(v) is str and token(v)
                ):
                    fields[k] = v
                    if len(fields) == 12:
                        break
            if fields:
                clean.append(fields)
                if len(clean) == 8:
                    break
        return clean

    def summary(self, now: float | None = None) -> dict:
        """The breakdown, in seconds (one decimal); phases the reply never reached are 0."""
        now = time.monotonic() if now is None else now
        r = lambda s: round(max(0.0, s), 1)   # noqa: E731
        waited = [[label, s] for label, s in self.waits.parts if label != "start-up"]
        startup = sum(s for label, s in self.waits.parts if label == "start-up")
        launched = self.launched if self.launched is not None else now
        prompt = (self.ready - launched) if self.ready is not None else 0.0
        memory = (self.asked - self.ready) if self.ready is not None and self.asked is not None else 0.0
        model = sum(s for s, _ in self.calls)
        tools = sum(sum(v) for v in self.tools.values())
        finish = (now - self.answered) if self.answered is not None else 0.0
        total = now - self.waits.t0
        firsts = sorted(f for _, f in self.calls if f is not None)
        out = {"total_s": r(total), "waited_s": r(sum(s for _, s in waited)),
               "waited": [{"for": label, "s": r(s)} for label, s in waited if s >= 0.5],
               "startup_s": r(startup), "prompt_s": r(prompt), "memory_s": r(memory),
               "model_s": r(model), "model_calls": len(self.calls),
               "first_token_s": r(self.calls[0][1]) if self.calls and self.calls[0][1] is not None else None,
               "first_token_median_s": r(firsts[len(firsts) // 2]) if firsts else None,
               "tools_s": r(tools),
               "tools": sorted(({"name": n, "s": r(sum(v)), "n": len(v)} for n, v in self.tools.items()),
                               key=lambda t: -t["s"]),
               "finish_s": r(finish)}
        if self.process:
            out["process"] = self.process
        if self.answered is not None and self.writing is not None:
            out["written_s"] = r(self.answered - self.writing)
        if self.worded is not None:
            out["first_words_s"] = r(self.worded - self.waits.t0)
        if self.session is not None:
            out["session"] = self.session
            if self.session_why:
                out["session_why"] = self.session_why
        if self.lost:
            out["lost"] = self.lost
        out.update(self.prepared)
        known = sum(out[k] for k in ("waited_s", "startup_s", "prompt_s", "memory_s", "model_s", "tools_s",
                                     "finish_s"))
        out["other_s"] = r(out["total_s"] - known)
        return out

    @staticmethod
    def line(model: str, title: str, s: dict) -> str:
        where = f" «{title}»" if title else ""
        kept = f" {s['process']}" if s.get("process") else ""
        written = f", written {s['written_s']}s" if "written_s" in s else ""
        slow = ", ".join(f"{t['name']} {t['s']:.0f}s" for t in s["tools"][:3] if t["s"] >= 1)
        return (f"{model}: reply{where}{kept} took {s['total_s']:.0f}s: waited {s['waited_s']:.0f}s, start-up "
                f"{s['startup_s']:.0f}s, prompt {s['prompt_s']:.0f}s, memory {s['memory_s']:.0f}s, model "
                f"{s['model_s']:.0f}s in {s['model_calls']} calls (first token {s['first_token_s']}s), tools "
                f"{s['tools_s']:.0f}s{f' ({slow})' if slow else ''}, finish {s['finish_s']:.0f}s, other "
                f"{s['other_s']:.0f}s{written}")


class Conversations:
    """Maps a client conversation to an instance talk id; writes it up after it goes idle."""

    def __init__(self):
        self.lock = threading.Lock()
        self.talks = json.loads(TALKS.read_text()) if TALKS.exists() else {}
        self.prepared: dict[str, tuple[str, float]] = {}

    def _save(self) -> None:
        """Whole or not at all: others read this file while it is saved (channel.route, runner.open_conversations), and
        a half-written one read as "no conversations" sent an alert to the wrong channel (Codex review, 2026-10-20)."""
        TALKS.parent.mkdir(exist_ok=True)
        tmp = TALKS.with_name(f".{TALKS.name}.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(json.dumps(self.talks, indent=1))
        os.replace(tmp, TALKS)

    @staticmethod
    def _key(model: str, messages: list[dict], cid: str | None = None) -> str:
        """A client that names its conversation (X-Shaft-Conversation: the web UI) is keyed by that name; any other by
        its first user message, so two web chats opening with "hi" are never one conversation."""
        if cid:
            return "cid:" + hashlib.sha256(json.dumps([model, cid]).encode()).hexdigest()[:16]
        first = next((m for m in messages if m.get("role") == "user"), {})
        return hashlib.sha256(json.dumps([model, first.get("content")], sort_keys=True).encode()).hexdigest()[:16]

    def current(self, model: str, messages: list[dict], cid: str | None = None) -> str | None:
        """The talk id of this conversation if it has one still going on (never creates one)."""
        with self.lock:
            t = self.talks.get(self._key(model, messages, cid))
            return t["talk_id"] if t and not t.get("written") else None

    def is_open(self, talk_id: str) -> bool:
        """A session still has an open conversation or an id reserved for its first turn."""
        with self.lock:
            return (any(t["talk_id"] == talk_id and not t.get("written") for t in self.talks.values())
                    or any(tid == talk_id for tid, _ in self.prepared.values()))

    def end(self, model: str, messages: list[dict], cid: str | None = None) -> str | None:
        """Close the conversation now (as SHAFT_IDLE_MINUTES of silence would): its talk id, or None if none is open."""
        with self.lock:
            t = self.talks.get(self._key(model, messages, cid))
            if not t or t.get("written"):
                return None
            t["written"] = True
            self._save()
            return t["talk_id"]

    def talk_id(self, model: str, messages: list[dict], cid: str | None = None, channel: str = "api") -> str:
        key = self._key(model, messages, cid)
        with self.lock:
            t = self.talks.get(key)
            if cid and not any(m.get("role") == "user" for m in messages):   # preparation
                if t and not t.get("written"):
                    return t["talk_id"]
                # Only a real reply opens the conversation on disk, where deploy, routing and recovery see it.
                reserved = self.prepared.get(key)
                talk_id = reserved[0] if reserved else f"api-{uuid.uuid4().hex[:10]}"
                self.prepared[key] = (talk_id, time.monotonic())
                return talk_id
            # A quiet conversation no longer holds a deploy back, so every message needs admission.
            with core.admitting():
                if t and not t.get("written"):
                    return self._touch(t, channel, cid)
                prepared = self.prepared.pop(key, None)
                t = {"talk_id": prepared[0] if prepared else f"api-{uuid.uuid4().hex[:10]}", "model": model}
                self.talks[key] = t
                return self._touch(t, channel, cid)

    def reserved(self, model: str, cid: str) -> str | None:
        """The talk id kept for a conversation prepared and not spoken in yet."""
        with self.lock:
            return (self.prepared.get(self._key(model, [], cid)) or (None,))[0]

    def _touch(self, t: dict, channel: str, cid: str | None) -> str:
        """Under self.lock."""
        t["last"] = time.time()
        t["channel"] = channel
        t["written"] = False
        if channel == "web" and cid and cid.startswith("web-") and cid[4:].isalnum():
            t["web_thread"] = cid
        else:
            t.pop("web_thread", None)
        self._save()
        return t["talk_id"]

    def replied(self, talk_id: str) -> None:
        """A reply in this conversation has just ended: its quiet time starts now, not when the request came in."""
        with self.lock:
            for t in self.talks.values():
                if t["talk_id"] == talk_id:
                    t["ended"] = time.time()
                    self._save()

    def write_up_idle(self, replying=lambda: set()) -> None:
        """Close and write up the conversations quiet for IDLE_MINUTES, counted from when the last reply ended — never
        one with a reply still running (`replying()`: their talk ids, asked under this lock, so a reply cannot end
        unseen in between). Idle time was counted from the request alone, so a reply longer than SHAFT_IDLE_MINUTES
        had its conversation written up under it, and the next message opened a new one (B12, review of 2026-10-24)."""
        with self.lock:
            # Drop unused ids from memory without scheduling recovery.
            cutoff = time.monotonic() - max(IDLE_MINUTES * 60, VOICE_SESSION_IDLE_S, TYPED_SESSION_IDLE_S)
            self.prepared = {k: entry for k, entry in self.prepared.items() if entry[1] > cutoff}
            names = set(instance_names())
            gone = [k for k, t in self.talks.items() if t.get("model") not in names]
            for k in gone:   # its instance was deleted (shaft delete): nothing to write up, nothing to keep
                log(f"api: conversation {self.talks.pop(k)['talk_id']} dropped — its instance no longer exists")
            running = replying()
            due = [t for t in self.talks.values() if not t.get("written") and t["talk_id"] not in running
                   and time.time() - max(t.get("last", 0), t.get("ended", 0)) > IDLE_MINUTES * 60]
            for t in due:
                t["written"] = True
            if due or gone:
                self._save()
        for model in sorted({t["model"] for t in due}):
            spawn_recover(model)


SERVED_WAIT_S = 10   # how long a reply stays registered for its handler to keep and send the answer
ANSWERED = SUP_DIR / "api-answered.json"
ANSWERED_KEPT = 500


class Answered:
    """The answers given to requests that carried an idempotency key (X-Shaft-Request-Id), newest ANSWERED_KEPT kept:
    the same key again is answered from here, never run again. Telegram sends its update id: an update replayed after
    the service restarted (telegram.py keeps it pending until it is answered) ran its whole reply a second time
    (Codex on e77d5e5). Only whole, non-streamed answers are kept; a request cut off before its answer runs again."""

    def __init__(self):
        self.lock = threading.Lock()

    def _read(self) -> dict:
        try:
            got = json.loads(ANSWERED.read_text())
            return got if isinstance(got, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:     # loud: a request asked again now runs again
            log(f"api: {ANSWERED} unreadable ({type(e).__name__}: {e}) — FAILED to recognise requests asked again")
            return {}

    @staticmethod
    def _key(model: str, request_id: str) -> str:
        return f"{model}:{request_id}"

    def get(self, model: str, request_id: str) -> dict | None:
        with self.lock:
            return (self._read().get(self._key(model, request_id)) or {}).get("answer")

    def put(self, model: str, request_id: str, answer: dict) -> None:
        with self.lock:
            done = self._read()
            done[self._key(model, request_id)] = {"ts": time.time(), "answer": answer}
            keep = dict(sorted(done.items(), key=lambda kv: kv[1].get("ts", 0))[-ANSWERED_KEPT:])
            ANSWERED.parent.mkdir(exist_ok=True)
            tmp = ANSWERED.with_name(f".{ANSWERED.name}.{os.getpid()}.{threading.get_ident()}")
            tmp.write_text(json.dumps(keep))
            os.replace(tmp, ANSWERED)


class Live:
    """Replies running now, by talk id, and the messages sent to them while they run. Until the agent process starts
    (it may wait for another conversation) they are held here; then each goes to its .tmp/interject-<talk id>.jsonl,
    one JSON line, which the agent reads at the start of each step.

    The file is the talk's, and requests in one talk may overlap: a retry after the client hung up waits for the
    instance while the first still replies, and is cancelled in turn. Every outstanding request of a talk is kept
    (`replies[talk_id]["requests"]`, oldest first). A message goes to the newest request whose agent has started — the
    one running, the run lock lets no other agent of the instance run — or, while none has, is held for the first that
    starts. The talk stays registered, and its file stays, until no request of it is outstanding; a starting agent
    clears what an earlier agent of the talk left unheard (that reply's client sends it again). Before this, each
    request owned the talk alone: begin and end unlinked the shared file (B19, review of 2026-10-24), and a cancelled
    newer request then dropped the registration of the older one still replying, so the janitor could close its
    conversation under it (Codex on e77d5e5)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.replies: dict[str, dict] = {}       # talk id -> {"requests": [entry, ...], "held": [line, ...]}

    @staticmethod
    def _rel(talk_id: str) -> str:
        return f".tmp/interject-{talk_id}.jsonl"

    def _drop(self, model: str, talk_id: str) -> None:
        """Remove the talk's file through its folder's descriptor: a link itself, never what it points to, and nothing
        in a folder reached through a link (unlink_beneath)."""
        unlink_beneath(instance_root(model), self._rel(talk_id))

    def running(self) -> set[str]:
        """The talk ids with a request outstanding: waiting for the instance or running."""
        with self.lock:
            return set(self.replies)

    def begin(self, model: str, talk_id: str) -> dict:
        entry = {"model": model, "talk_id": talk_id, "started": False}
        with self.lock:
            if talk_id not in self.replies:             # no request of this talk to read it: a crashed run's leftovers
                self._drop(model, talk_id)
                self.replies[talk_id] = {"requests": [], "held": []}
            self.replies[talk_id]["requests"].append(entry)
        return entry

    def _write(self, entry: dict, line: dict) -> None:
        safe_write(instance_root(entry["model"]), self._rel(entry["talk_id"]),
                   json.dumps(line, ensure_ascii=False) + "\n", append=True)

    def started(self, entry: dict) -> None:
        with self.lock:
            talk = self.replies[entry["talk_id"]]
            self._drop(entry["model"], entry["talk_id"])   # an earlier agent's, unheard: its client sends it again
            entry["started"] = True
            held, talk["held"] = talk["held"], []
            for line in held:
                self._write(entry, line)

    def interject(self, talk_id: str, text: str, voice: bool = False, manner: str = "",
                  surface: dict | None = None) -> bool:
        """`voice`: the operator spoke it; the agent records it on the interjection's episode.
        `manner`: device-measured phrasing notes for a spoken interjection."""
        line = {"text": text, **({"voice": True} if voice else {}),
                **({"manner": manner} if voice and manner else {}),
                **({"surface": surface} if surface is not None else {})}
        with self.lock:
            talk = self.replies.get(talk_id)
            if talk is None:
                return False
            running = [e for e in talk["requests"] if e["started"]]
            if running:
                self._write(running[-1], line)
            else:
                talk["held"].append(line)
            return True

    def end(self, entry: dict) -> None:
        with self.lock:
            talk = self.replies.get(entry["talk_id"])
            if talk is None or not any(e is entry for e in talk["requests"]):
                return
            talk["requests"] = [e for e in talk["requests"] if e is not entry]   # by identity: twins compare equal
            if not talk["requests"]:                    # the last of the talk: nobody can read the file any more
                del self.replies[entry["talk_id"]]
                self._drop(entry["model"], entry["talk_id"])


class TalkHolds:
    """The conversations the operator is having aloud now, by talk id. Each is registered as a reply is (runner.Reply),
    so no cycle holds the instance until it ends: with Talk open, pausing the cycle that had begun between two turns took 9
    to 14 s of every answer (2026-12-19). A cycle on a cloud model goes on beside it (alongside.py, #419), any other pauses.
    It ends when the operator closes Talk, or TALK_HOLD_S
    after its last sign of life (Talk opened, words being said, an answer given); the instance itself is taken only by
    the replies and their preparation."""

    def __init__(self, running=lambda: set()):
        """`running()`: the talk ids with a reply outstanding. A conversation's time does not run out under its reply."""
        self.lock = threading.Lock()
        self.held: dict[str, list] = {}          # talk id -> [its registration, when it runs out, its time, its model]
        self.running = running

    def keep(self, model: str, talk_id: str, seconds: float) -> None:
        if seconds <= 0 or paused(model):
            return
        with self.lock:
            until = time.monotonic() + seconds
            if talk_id in self.held:
                self.held[talk_id][1:3] = [until, seconds]
                return
            self.held[talk_id] = [Reply(model, alongside.TALKING).__enter__(), until, seconds, model]
            if len(self.held) == 1:
                threading.Thread(target=self._expire, daemon=True, name="talk-holds").start()
        log(f"{model}: the operator talks with it aloud: its cycles leave it to him")

    def holds(self, talk_id: str) -> bool:
        with self.lock:
            return talk_id in self.held

    def ids(self) -> set[str]:
        with self.lock:
            return set(self.held)

    def end(self, talk_id: str) -> None:
        with self.lock:
            if held := self.held.pop(talk_id, None):
                held[0].__exit__(None, None, None)

    def _expire(self) -> None:
        while True:
            with self.lock:
                now, running = time.monotonic(), self.running()
                for talk_id, held in list(self.held.items()):
                    if paused(held[3]):                  # `shaft kill` waits for what is registered
                        held[1] = now
                    elif talk_id in running:
                        held[1] = now + held[2]
                    if held[1] <= now:
                        self.held.pop(talk_id)[0].__exit__(None, None, None)
                if not self.held:
                    return
            threading.Event().wait(0.5)


def memory_short() -> bool:
    """macOS says that memory is under pressure (kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical).
    False where the system does not say."""
    try:
        level, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        sysctl = ctypes.CDLL(None).sysctlbyname
    except (OSError, AttributeError):
        return False
    return sysctl(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level), ctypes.byref(size), None,
                  ctypes.c_size_t(0)) == 0 and level.value > 1


ROOM = re.compile(r"^(?:Pages (?:free|purgeable)|File-backed pages): +(\d+)\.$", re.M)


def room_gb() -> float | None:
    """What macOS can hand out without compressing or swapping anything, in GB (vm_stat); None when it does not say. Its
    own "memory free percentage" also counts what programs use. Speculative pages are among the file-backed ones."""
    try:
        said = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    size, pages = re.search(r"page size of (\d+) bytes", said), ROOM.findall(said)
    return int(size[1]) * sum(map(int, pages)) / 1e9 if size and len(pages) == 3 else None


def has_room(gb: float) -> bool:
    """Memory to spare for what nobody asked for yet: not when it is short, nor when the system does not say."""
    return not memory_short() and (room := room_gb()) is not None and room >= gb


@contextlib.contextmanager
def beside_cycle(name: str):
    """Yields Warm.reply's `on_wait` for a typed preparation that finds a cycle at work: it asks the cycle to go on beside
    it (alongside.prepare), as it would beside the reply itself, until the preparation is over. Asked only once the
    instance is found busy: a process already up needs nothing of the cycle. Only a cycle that goes on beside a typed reply
    is asked; one that does not let go at once is at its own checks: the preparation gives up, and it loses nothing."""
    with contextlib.ExitStack() as held:
        until = None

        def waits() -> bool:
            nonlocal until
            if runner.replying(name):
                return False
            if until is None:
                if not has_room(PREPARE_ROOM_GB) or not alongside.allowed(name) or not runner.knows_beside(name):
                    return False
                held.enter_context(alongside.prepare(name))
                until = time.monotonic() + PREPARE_BESIDE_WAIT_S
            return time.monotonic() < until
        yield waits


class VoiceSessions:
    """Warm processes by conversation and mode. Speech and typed web chat use different prompts and budgets.
    The sweep ends quiet sessions after their idle limit, write-up, pause, deletion or process exit,
    or when what the instance may use changed (tools switched off, shared folders).
    The client can end both at once. Update and delete also reach them through runner.end_warm."""

    SWEEP_S = 1.0
    LENT_SHORT = "made ready beside a cycle, and memory is short"

    def __init__(self, is_open=lambda talk_id: True):
        self.lock = threading.Lock()
        self.sessions: dict[tuple[str, bool], Warm] = {}
        self.is_open = is_open
        self.sweeper: threading.Thread | None = None

    def get(self, model: str, talk_id: str, idle_s: int | None = None, pick: dict | None = None) -> Warm:
        """The conversation's session, made (with no process yet: its first turn starts one) if it has none. `idle_s`:
        how long it stays up between turns when not the voice default (a Co-work conversation's). `pick`: the model the
        operator picked for this turn (chatmodel): a session on another is ended, waiting for a turn it still runs."""
        return self._get(model, talk_id, False, idle_s, pick)

    def typed(self, model: str, talk_id: str, pick: dict | None = None) -> Warm | None:
        """None when making room would hold up the reply."""
        return self._get(model, talk_id, True, TYPED_SESSION_IDLE_S, pick)

    def _get(self, model, talk_id, typed, idle_s, pick, preparing=False):
        from . import chatmodel
        key = talk_id, typed
        while True:
            with self.lock:
                changed = next((s for (tid, _), s in self.sessions.items() if tid == talk_id and not s.closed
                                and (s.name != model or chatmodel.key(s.model) != chatmodel.key(pick))), None)
                if changed and preparing:
                    return None   # only a reply may replace a session on another model
                s = self.sessions.get(key)
                evict = None
                if typed and not changed and (s is None or s.closed):
                    kept = [w for (_, writing), w in self.sessions.items() if writing and not w.closed]
                    candidates = [w for w in kept if w.name == model] or (kept if len(kept) >= 3 else [])
                    if candidates:
                        evict = min((w for w in candidates if not w.busy()), key=lambda w: w.last, default=None)
                        if evict is None:
                            return None
                if not changed and not evict:
                    if s is None or s.closed:
                        s = self.sessions[key] = Warm(model, "api", ["answer", "--loop"], talk_id,
                                                     **({"model": dict(pick)} if pick else {}))
                        s.typed = typed
                    if idle_s:
                        s.idle_s = idle_s
                    if self.sweeper is None:
                        self.sweeper = threading.Thread(target=self._sweep_forever, daemon=True)
                        self.sweeper.start()
                    return s
            # Never keep the registry locked while a process exits. Check again after closing it.
            if changed:
                changed.close("the chat's model changed")
            elif not self._end_quiet((evict.talk_id, True), evict, "making room for another typed reply"):
                return None

    def _end_quiet(self, key, session, why, still=lambda: True):
        if not session.close(why, wait=False, still=still):
            return False
        with self.lock:
            if self.sessions.get(key) is session:
                del self.sessions[key]
        return True

    def end(self, talk_id: str, why: str) -> bool:
        """End both sessions. The sweep ends any still replying once their turn is over."""
        with self.lock:
            sessions = [(key, s) for key, s in self.sessions.items() if key[0] == talk_id]
        ended = False
        for key, s in sessions:
            if self._end_quiet(key, s, why):
                ended = True
        return ended

    def stop_typed_preparations(self, name: str) -> None:
        """A reply to a message is worth more than preparing for one that may never be sent."""
        with self.lock:
            stops = [s.stop_preparing for s in self.sessions.values() if s.name == name and s.typed]
        for stop in filter(None, stops):
            stop()

    def why_end(self, s: Warm, names: set[str]) -> str | None:
        if s.closed:
            return "ended"
        if s.name not in names:
            return "its instance no longer exists"
        if paused(s.name):
            return "its instance is paused"
        if not self.is_open(s.talk_id):
            return "its conversation ended"
        if s.started and not s.alive():         # killed, crashed or stopped: the next turn makes a new session
            return "its process ended"
        if s.access_changed():                  # quiet, it would keep a folder no longer shared until the next turn
            return "what its instance may use changed"
        if s.lent and not has_room(PREPARE_ROOM_GB / 2):
            return self.LENT_SHORT
        idle, quiet = s.idle_s or VOICE_SESSION_IDLE_S, time.monotonic() - s.last
        if s.typed and idle > TYPED_SESSION_TIGHT_S < quiet and (self._used_since(s) or memory_short()):
            idle = TYPED_SESSION_TIGHT_S
        if quiet > idle:
            return f"no turn for {idle}s"
        return None

    def _used_since(self, s: Warm) -> bool:
        """Another typed process is up and was used after this one: each holds about a gigabyte."""
        with self.lock:
            return any(w is not s and w.typed and not w.closed and w.last > s.last for w in self.sessions.values())

    def sweep(self) -> None:
        """End the sessions that are over (why_end); a session in a turn is left for the next sweep."""
        with self.lock:
            sessions = list(self.sessions.items())
        if not sessions:
            return
        names = set(instance_names())
        for key, s in sessions:
            if s.lent and (stop := s.stop_preparing) and not has_room(PREPARE_ROOM_GB / 2) and not s.wanted:
                stop()                           # its process is ended by the next sweep (why_end)
            if s.busy() or not (why := self.why_end(s, names)):
                continue
            # A reply may have used it, or come for it, while memory was looked at: it is that reply's then.
            still = (lambda s=s: s.lent and not s.wanted) if why == self.LENT_SHORT else (lambda: True)
            self._end_quiet(key, s, f"session over: {why}", still)

    def _sweep_forever(self) -> None:
        """Sweeps while there are sessions; the next get() starts it again. It waits on an Event, never time.sleep: a
        thread left sleeping for ever took the sleeps another part of the process counted on (a test's patched
        time.sleep in the scheduler's loop ran out under it)."""
        while not threading.Event().wait(self.SWEEP_S):
            try:
                self.sweep()
            except Exception as e:   # never the end of the sweeps
                log(f"api: sessions sweep FAILED: {type(e).__name__}: {e}")
            with self.lock:
                if not self.sessions:
                    self.sweeper = None
                    return


def _chunk(cid: str, model: str, delta: dict, finish: str | None = None, **extra) -> bytes:
    """One stream chunk; `extra` adds top-level keys OpenAI clients ignore (the last carries interjections_heard)."""
    return b"data: " + json.dumps({"id": cid, "object": "chat.completion.chunk", "created": int(time.time()),
                                   "model": model, "choices": [{"index": 0, "delta": delta,
                                                                "finish_reason": finish}], **extra}).encode() + b"\n\n"


def _note(ev: dict) -> str | None:
    """Tool activity and status as human-readable reasoning lines."""
    t = ev["type"]
    if t == "status" and ev.get("phase") not in ("reading my memory", "started"):
        return f"{ev['phase']}{' · ' + ev['detail'] if ev.get('detail') else ''}\n"
    if t == "tool_start":
        return f"⚙ {ev['name']} {ev.get('args', '')[:120]}\n"
    if t == "tool_end":
        return f"{'✓' if ev['ok'] else '✗'} {ev['name']}\n"
    if t == "retry":
        return f"reply cut off at {ev['old']} tokens — asking again with {ev['new']}\n"
    if t == "heard":
        return f"↪ read your new message: {' '.join(ev.get('text', '').split())[:120]}\n"
    return None


def no_answer(ended: dict) -> str:
    """Explain why the reply stopped before answering."""
    if ended.get("ended_by") == "repeating":
        return (f"{core.UNANSWERED}I kept making the same request and got nowhere. "
                "Ask me again, or tell me what to do differently.")
    return f"{core.UNANSWERED}I ran out of steps. Ask me to go on."


class Handler(BaseHTTPRequestHandler):
    server_version = "shaft-api/1"
    reply_queue = ReplyQueue()
    conversations: Conversations
    live: Live
    answered: Answered | None = None
    holds = TalkHolds()                    # the conversations being had aloud now (serve gives it the live replies)
    voice: VoiceSessions | None = None     # the warm sessions (serve makes them; None: every turn runs cold)

    def log_message(self, fmt, *args):
        log("api " + (fmt % args))

    def _json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if talk := getattr(self, "_response_talk", None):
            self.send_header("X-Shaft-Talk", talk)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, message: str, kind: str = "invalid_request_error") -> None:
        self._json(code, {"error": {"message": message, "type": kind}})

    def _authorised(self) -> bool:
        key = secrets_env().get("SHAFT_API_KEY", "")
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not key or not secrets.compare_digest(given, key):
            self._error(401, "invalid API key", "authentication_error")
            return False
        login = (self.headers.get("Tailscale-User-Login") or "").lower()
        if login not in allowed_logins():
            self._error(403, f"tailnet user {login or '(none)'} is not allowed", "permission_error")
            log(f"api refused tailnet user {login or '(none)'}")
            return False
        return True

    def do_GET(self):
        if not self._authorised():
            return
        if self.path.rstrip("/") == "/v1/models":
            return self._json(200, {"object": "list", "data": [
                {"id": n, "object": "model", "created": 0, "owned_by": "shaft"} for n in instance_names()]})
        self._error(404, f"no route {self.path}")

    def _inbox_authorised(self) -> bool:
        """The inbox key alone, or the chat key with an allowed tailnet login."""
        inbox_key = secrets_env().get("SHAFT_INBOX_KEY", "")
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if inbox_key and given and secrets.compare_digest(given, inbox_key):
            return True
        return self._authorised()

    def _inbox(self, name: str) -> None:
        from . import messages
        if name not in instance_names():
            return self._error(404, f"no instance {name!r}; instances: {', '.join(instance_names())}")
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        text, source, wake = raw.decode(errors="replace"), self.headers.get("X-Shaft-Source", ""), False
        if (self.headers.get("Content-Type") or "").startswith("application/json"):
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._error(400, "body is not valid JSON")
            if isinstance(body, dict) and "text" in body:
                text, source, wake = str(body["text"]), str(body.get("source") or source), bool(body.get("wake"))
            else:                                   # any JSON payload (a webhook's): kept whole, readable
                text = json.dumps(body, indent=1, ensure_ascii=False)
        if not source and (event := self.headers.get("X-GitHub-Event")):
            source = f"github:{event}"
        source = (source or "outside").strip().lower()
        wake = wake or self.headers.get("X-Shaft-Wake", "").lower() in ("1", "true", "yes")
        recent = [m for m in messages.history() if m["to"] == name and m.get("kind") == "external"
                  and m["ts"] >= datetime.fromtimestamp(time.time() - 3600).isoformat(timespec="seconds")]
        if len(recent) >= INBOX_PER_HOUR:
            return self._error(429, f"{name} got {len(recent)} outside messages in the last hour "
                                    f"(SHAFT_INBOX_PER_HOUR={INBOX_PER_HOUR}); try later", "rate_limit_error")
        try:
            path = messages.deliver_external(name, text, source)
        except ValueError as e:
            return self._error(400, str(e))
        woke = self._wake(name) if wake else "not asked to wake: read at its next scheduled wake"
        with (SUP_DIR / DOORBELL_LOG).open("a") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "instance": name,
                                "source": source, "file": path.name, "wake": woke}) + "\n")
        self._json(202, {"delivered": path.name, "instance": name, "source": source, "wake": woke})

    def _wake(self, name: str) -> str:
        from .autonomy import start_wake
        since = datetime.fromtimestamp(time.time() - 3600).isoformat(timespec="seconds")
        try:
            rows = [json.loads(l) for l in jsonl_lines((SUP_DIR / DOORBELL_LOG).read_text()) if l.strip()]
        except (OSError, ValueError):
            rows = []
        woken = sum(1 for r in rows if r["instance"] == name and r["ts"] >= since and r["wake"].startswith("started"))
        if woken >= INBOX_WAKES_PER_HOUR:
            return (f"not woken: {woken} doorbell wakes in the last hour (SHAFT_INBOX_WAKES_PER_HOUR="
                    f"{INBOX_WAKES_PER_HOUR}); read at its next scheduled wake")
        try:
            return start_wake(name)
        except RuntimeError as e:
            return f"not woken: {e}; read at its next wake"

    def do_POST(self):
        route = self.path.rstrip("/")
        if route.startswith("/v1/inbox/"):
            if self._inbox_authorised():
                self._inbox(route.removeprefix("/v1/inbox/"))
            return
        if not self._authorised():
            return
        if route not in ("/v1/chat/completions", "/v1/chat/interject", "/v1/chat/end", "/v1/chat/warm"):
            return self._error(404, f"no route {self.path}")
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._error(400, "body must be JSON")
        if not isinstance(body, dict):
            return self._error(400, "body must be a JSON object")
        model = body.get("model")
        if model not in instance_names():
            return self._error(404, f"no instance {model!r}; models: {', '.join(instance_names())}")
        cid = self.headers.get("X-Shaft-Conversation") or None
        if cid is not None and not CONVERSATION_ID.match(cid):
            return self._error(400, "X-Shaft-Conversation is 1-64 letters, digits, - or _")
        channel = (self.headers.get("X-Shaft-Channel") or "api").strip().lower()
        if channel not in ("api", *CLIENT_CHANNELS):
            return self._error(400, f"X-Shaft-Channel is one of {', '.join(CLIENT_CHANNELS)} (or absent), not {channel!r}")
        app = self.headers.get("User-Agent", "an app")
        pick = None                              # the model the operator picked for this reply (chatmodel)
        if body.get("shaft_model") is not None and route in ("/v1/chat/completions", "/v1/chat/warm"):
            from . import chatmodel
            asked = body["shaft_model"]
            try:
                if not isinstance(asked, dict):
                    raise chatmodel.Refused("shaft_model is {model, effort}")
                pick = chatmodel.pick(model, asked.get("model"), asked.get("effort"))
            except chatmodel.Refused as e:
                return self._error(400, str(e))
        if route == "/v1/chat/warm":
            messages = body.get("messages")
            if not cid or not isinstance(messages, list) or any(
                    not isinstance(m, dict) or m.get("role") != "system" for m in messages):
                return self._error(400, "warm needs X-Shaft-Conversation and a list of system messages")
            if body.get("typed") is True:
                if channel != "web" or set(body) - {"model", "messages", "typed", "shaft_model", "surface"}:
                    return self._error(400, "typed preparation takes only web chat settings")
                return self._warm(model, messages, app, cid, channel, pick=pick, typed=True,
                                  surface=screens.parse(body.get("surface")))
            text = body.get("text", "")
            if not isinstance(text, str):
                return self._error(400, "text is what the operator has said so far")
            if body.get("over") is True:          # the operator closed Talk
                if talk_id := self.conversations.current(model, messages, cid) or self.conversations.reserved(model, cid):
                    self.holds.end(talk_id)
                return self._json(200, {"warming": False, "why": "the conversation is over"})
            history = body.get("history", [])
            if not isinstance(history, list) or any(not isinstance(m, dict) or m.get("role") not in ("user", "assistant")
                                                    for m in history):
                return self._error(400, "history is the conversation so far: user and assistant messages")
            return self._warm(model, messages + history, app, cid, channel, body.get("cowork") is True, pick,
                              text.strip(), body.get("tones") is True, changed=body.get("changed") is True)
        messages = body.get("messages") or []
        if route == "/v1/chat/end":
            return self._end(model, messages, cid)
        if not messages or messages[-1].get("role") != "user":
            return self._error(400, "messages must end with a user message")
        voice = body.get("voice") is True        # the last user message was spoken; anything else: typed
        manner = body.get("manner", "")
        if not isinstance(manner, str) or len(manner) > 4000:
            return self._error(400, "manner must be a string of at most 4000 characters")
        manner = manner.strip() if voice else ""
        surface = screens.parse(body["surface"]) if "surface" in body else None
        if route == "/v1/chat/interject":
            return self._interject(model, messages, cid, channel, voice, manner, surface=surface)
        rid = self.headers.get("X-Shaft-Request-Id") or None
        if rid is not None and not CONVERSATION_ID.match(rid):
            return self._error(400, "X-Shaft-Request-Id is 1-64 letters, digits, - or _")
        self._chat(model, messages, bool(body.get("stream")), app, cid, channel, rid, voice, body.get("cowork") is True,
                   pick, body.get("tones") is True, manner, surface=surface)

    @staticmethod
    def _request(messages: list[dict], talk_id: str, app: str, voice: bool, channel: str = "api",
                 cowork: bool = False, tones: bool = False, manner: str = "", surface: dict | None = None) -> dict:
        """`channel`: a typed turn where the operator sees the working lines (INTERIM_CHANNELS) is told so. `cowork`:
        spoken in the Mac's Co-work mode (web_chat.cowork_thread): the agent answers with a delivery tag.
        `tones`: its voice can say a sentence in a tone (tones.py).
        `manner`: device-measured phrasing notes for a spoken turn (manner.py)."""
        note = VOICE_STEP_NOTE if voice else INTERIM_NOTE if channel in INTERIM_CHANNELS else LAST_STEP_NOTE
        if voice and not cowork and channel == "web":
            note += "\n\n" + END_TALK_NOTE
        return {"messages": [*(m for m in messages if m.get("role") == "system"),
                             {"role": "system", "content": note},
                             *(m for m in messages if m.get("role") != "system")],
                "talk_id": talk_id, "client": app.split()[0][:40], **({"voice": True} if voice else {}),
                **({"cowork": True} if voice and cowork else {}), **({"tones": True} if voice and tones else {}),
                **({"manner": manner} if voice and manner else {}),
                **({"surface": surface} if surface is not None else {})}

    @staticmethod
    def _on_local_model(name: str, pick: dict | None) -> bool:
        from . import chatmodel
        try:
            url = chatmodel.env(name, pick).get("LLM_BASE_URL") if pick else ""
            return localmodel.is_service(url or runner.instance_config(name).get("LLM_BASE_URL", ""))
        except (Exception, SystemExit):      # noqa: BLE001 — the launch refuses it, saying why
            return False

    def _warm(self, model: str, messages: list[dict], app: str, cid: str, channel: str, cowork: bool = False,
              pick: dict | None = None, text: str = "", tones: bool = False, changed: bool = False,
              *, typed: bool = False, surface: dict | None = None) -> None:
        """`text`: the operator is speaking, and this is what was heard so far. A running session then prepares again
        (template talk.prepare); `changed` reopens it after an interrupted spoken answer."""
        start = time.monotonic()
        why = b = None
        mode = "typed" if typed else "voice"
        if typed and not PREPARE_TYPED:
            why = "typed preparation is off"
        elif Handler.voice is None or (TYPED_SESSION_IDLE_S if typed else VOICE_SESSION_IDLE_S) <= 0:
            why = "warm sessions are off"
        elif paused(model):
            why = "the instance is paused"
        elif typed and self._on_local_model(model, pick):
            why = "the local model may have to be loaded first"     # minutes, with the instance held: only for a reply
        elif typed and (runner.replying(model) or runner.settling(model).locked()
                        or (b := busy_with(model))
                        and not (PREPARE_BESIDE and CYCLES_BESIDE_TYPED and b.startswith("live "))):
            why = "the instance is busy"
        else:
            try:
                # None starts while a deploy restarts the services. One running never holds a restart up (it ends with
                # the API): preparing takes seconds, and the barrier gives up after ten.
                with core.admitting():
                    talk_id = self.conversations.talk_id(
                        model, [m for m in messages if m.get("role") == "system"], cid, channel)
                request = self._request(messages, talk_id, app, not typed, channel, cowork, tones, surface=surface)
                request["type"] = "warm"
                if text and not typed:
                    request["text"] = text
                if changed and not typed:
                    request["changed"] = True
                if not typed and (not cowork or text):            # Co-work listens all day: only a request being said holds
                    self.holds.keep(model, talk_id, COWORK_HOLD_S if cowork else TALK_HOLD_S)

                def skip() -> bool:
                    nonlocal why
                    if paused(model):
                        why = "the instance is paused"
                    elif talk_id in self.live.running():
                        why = "the conversation has a reply running or queued"
                    return why is not None

                def on_event(ev: dict) -> None:
                    nonlocal why
                    if ev.get("type") == "error":
                        why = "the agent rejected the warm-up"

                if not skip():
                    if typed:
                        session = Handler.voice._get(model, talk_id, True, TYPED_SESSION_IDLE_S, pick, preparing=True)
                        with beside_cycle(model) if b else contextlib.nullcontext() as on_wait:
                            code = session.reply(request, on_event, cancelled=skip, on_wait=on_wait) if session else Warm.BUSY
                    else:
                        session = Handler.voice.get(model, talk_id, COWORK_SESSION_IDLE_S if cowork else None,
                                                    **({"pick": pick} if pick else {}))
                        code = session.reply(request, on_event, cancelled=skip, on_wait=lambda: self.holds.holds(talk_id))
                    if code is not None:
                        why = {Warm.BUSY: f"the instance or {mode} session is busy",
                               Warm.UNSUPPORTED: "the agent does not support typed preparation",
                               Warm.ALREADY: f"the {mode} session is already running",
                               Warm.CLOSED: f"the {mode} session ended",
                               REFUSED: "the supervisor refused to start the agent"}.get(code, "the agent exited")
            except core.Restarting as e:
                why = str(e)
            except Exception as e:
                why = f"{type(e).__name__}: {e}"
        if why is not None:
            log(f"{model}: {mode} session not warmed ({why})")
            return self._json(200, {"warming": False, "why": why})
        log(f"{model}: {mode} session warmed in {time.monotonic() - start:.1f}s")
        self._json(200, {"warming": True})

    def _end(self, model: str, messages: list[dict], cid: str | None) -> None:
        """POST /v1/chat/end: the conversation is over. The write-up is scheduled now (202) and finishes in the
        background, instead of after SHAFT_IDLE_MINUTES. 202 is not a finished journal entry."""
        if not cid and not messages:
            return self._error(400, "which conversation? X-Shaft-Conversation, or its messages")
        talk_id = self.conversations.current(model, messages, cid)
        if not talk_id:
            return self._error(404, f"no open conversation with {model} to end", "not_found")
        if talk_id in self.live.replies:
            return self._error(409, f"{model} is still replying: stop the reply first", "conflict")
        self.conversations.end(model, messages, cid)
        self.holds.end(talk_id)
        if Handler.voice is not None:
            Handler.voice.end(talk_id, "its conversation was ended by its client")
        spawn_recover(model)
        log(f"api: conversation {talk_id} with {model} ended by its client")
        self._json(202, {"ended": talk_id})

    def _interject(self, model: str, messages: list[dict], cid: str | None = None, channel: str = "api",
                   voice: bool = False, manner: str = "", surface: dict | None = None) -> None:
        """The last user message joins the reply running in this conversation (same first user message)."""
        text = _last_text(messages)
        if not text:
            return self._error(400, "the message to add is empty")
        talk_id = self.conversations.current(model, messages, cid)
        try:
            ok = bool(talk_id) and self.live.interject(talk_id, text, voice, manner, surface=surface)
        except (OSError, UnsafePath) as e:
            return self._error(500, f"could not pass it to {model}: {e}", "server_error")
        if not ok:
            return self._error(409, f"{model} is not replying in this conversation now: send it as a new message",
                               "conflict")
        log(f"api: a message for {model}'s running reply ({talk_id})")
        self._json(202, {"interjected": True, "talk_id": talk_id})

    def _client_gone(self) -> bool:
        """The client hung up: its socket is readable and a peek returns no data."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _warm_turn(self, model: str, talk_id: str, request: dict, live: dict, events: queue.Queue, answered, errored,
                   stops: list, cancelled, started=None, pick: dict | None = None, timing=None) -> tuple[int | str | None, str | None]:
        """One turn in the conversation's warm process (VoiceSessions): the same request and events as a turn
        in a process of its own. Messages sent while it waited reach the agent before the request does (Live.started
        first: the process is already running and may take its first step at once). Returns (the process's exit code,
        or None when it is still up for the next turn — or REFUSED; its stderr's tail when it ended).
        Warm.CLOSED means an unaccepted typed request can still run cold."""
        voice = request.get("voice") is True

        def on_start(stop) -> None:
            if not voice:
                timing.process = "warm" if session.started == launches else "started"
                timing.prepared_before_send = session.prepared_at is not None and session.prepared_at < timing.sent
                session.prepared_at = None
            if started is not None:
                started()
            events.put({"type": "status", "phase": "started"})
            stops.append(stop)
            try:
                self.live.started(live)
            except (OSError, UnsafePath) as e:
                log(f"api: could not pass held messages to {model}: {e}")

        said: list[str] = []                      # the step being written: at the end, the answer
        called = False                            # a model call is over: more text after it is another step's

        def on_event(ev: dict) -> None:
            if ev.get("type") == "done":          # the supervisor's own word
                return
            nonlocal called
            if ev.get("type") in ("tool_start", "retry") or called and ev.get("type") == "content":
                said.clear()                      # narration, or an attempt thrown away: not the answer
            called = ev.get("type") == "usage" or called and ev.get("type") != "content"
            if voice and ev.get("type") == "content":
                said.append(ev["text"])
            if ev.get("type") == "turn_end":
                if voice and ev.get("ended_by") not in (None, "answer"):       # the answer is what the operator is told
                    said[:] = [no_answer(ev)]
                answered.set()
            if ev.get("type") == "error":
                errored.set()
            events.put(ev)

        for _ in range(3):                        # a session the sweep ended just now: the next one takes the turn
            if voice:
                session = Handler.voice.get(model, talk_id, COWORK_SESSION_IDLE_S if request.get("cowork") else None,
                                            **({"pick": pick} if pick else {}))
            else:
                session = Handler.voice.typed(model, talk_id, pick)
                if session is None:
                    return Warm.CLOSED, None
                launches = session.started
            code = session.reply(request, on_event, on_start, cancelled=cancelled.is_set)
            if pick and (session.model or {}).get("fallback"):
                pick["fallback"] = session.model["fallback"]
            if not voice or code != Warm.CLOSED:
                break
        else:
            raise RuntimeError(f"{model}'s voice session kept ending before it could take the turn")
        stops.clear()                             # over: a late Stop must not reach the next turn
        if voice and code is None and said and answered.is_set() and not errored.is_set():
            request["answer"] = "".join(said)     # _get_ready_again
        return code, (session.stderr_tail() if code is not None else None)

    def _get_ready_again(self, model: str, talk_id: str, request: dict, pick: dict | None = None) -> None:
        """An answer was given in a conversation the operator is having aloud: what it changed (a promise, a correction)
        is put in the kept prompt now, while he listens, not when he has spoken again."""
        if not self.holds.holds(talk_id):         # he closed Talk, or no Talk holds it: nothing to get ready for
            return
        session = Handler.voice.get(model, talk_id, **({"pick": pick} if pick else {}))
        again = {**{k: v for k, v in request.items() if k not in ("answer", "manner", "surface")},
                 "type": "warm", "again": True,
                 "messages": [*request["messages"], {"role": "assistant", "content": request["answer"]}]}
        try:
            session.reply(again, lambda ev: None, cancelled=lambda: paused(model))
        except Exception as e:
            log(f"{model}: voice session not prepared for the next turn ({type(e).__name__}: {e})")

    @staticmethod
    def _timed(model: str, title: str, talk_id: str, channel: str, timing: Timing, answered: bool,
               spoken: str = "") -> dict | None:
        """Log where a finished reply's time went (supervisor.log and REPLY_TIMINGS) and return the breakdown; never
        costs the reply: a breakdown that cannot be made or written is None. `spoken`: "talk" or "cowork" for a turn
        said aloud, so that voice is measured apart from typing."""
        try:
            spent = timing.summary()
            log(Timing.line(model, title, spent))
            row = {"ts": datetime.now().isoformat(timespec="seconds"), "instance": model, "talk_id": talk_id,
                   "channel": channel, "title": title[:120], "answered": answered,
                   **({"prepared": True} if timing.prepared_before_send and timing.process == "warm" else {}),
                   **({"spoken": spoken} if spoken else {}), **spent}
            with (SUP_DIR / REPLY_TIMINGS).open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            # Keep the new measurements in the log only: the web stream carries its original breakdown.
            return {k: v for k, v in spent.items() if k not in ("process", "written_s")}
        except Exception:
            return None

    def _chat(self, model: str, messages: list[dict], stream: bool, app: str, cid: str | None = None,
              channel: str = "api", rid: str | None = None, voice: bool = False, cowork: bool = False,
              pick: dict | None = None, tones: bool = False, manner: str = "", surface: dict | None = None) -> None:
        asked = time.monotonic()
        events: queue.Queue = queue.Queue()
        procs: list = []
        if rid and not stream:
            if Handler.answered is None:
                Handler.answered = Answered()
            if (done := Handler.answered.get(model, rid)) is not None:
                log(f"api: {model}: request {rid} was answered already — the same answer, not run again")
                self._response_talk = done.get("talk_id")
                return self._json(200, {**done, "replayed": True})   # its client tells a kept answer from a new one
        try:
            talk_id = self.conversations.talk_id(model, messages, cid, channel)
        except core.Restarting as e:
            return self._error(503, str(e), "server_error")
        self._response_talk = talk_id
        title = unquote(self.headers.get("X-Shaft-Thread-Title", ""))
        with self.conversations.lock:
            self.conversations.talks[self.conversations._key(model, messages, cid)]["title"] = title
            self.conversations._save()
        live = self.live.begin(model, talk_id)
        idle = VOICE_SESSION_IDLE_S if voice else TYPED_SESSION_IDLE_S
        warm = stream and (voice or channel == "web") and Handler.voice is not None and idle > 0 and not paused(model)
        stops: list = []                         # a warm turn's own stop (Warm.reply on_start)
        request = self._request(messages, talk_id, app, voice, channel, cowork, tones, manner, surface=surface)
        if voice:
            from .autonomy import wake_interval
            with contextlib.suppress(Exception, SystemExit):   # an unreadable config makes no promise
                if not paused(model) and alongside.allowed(model) and wake_interval(model) is not None:
                    request["works_beside"] = True

        waits = Waits()
        timing = Timing(waits)
        timing.sent = asked
        if not voice:
            timing.process = "cold"
        logged_wait = []

        def log_wait(outcome: str = "") -> None:
            if not logged_wait:
                logged_wait.append(True)
                try:      # a log that cannot be written must never cost the reply, nor leave its ticket in the queue
                    log(waits.line(model, title, outcome))
                except Exception:
                    pass

        def has_it() -> None:                    # the instance: this reply no longer waits for it
            log_wait()
            reply.served()

        def driver(proc):
            retry = warm and not voice and live["started"]
            if not voice:
                timing.process = "cold"
            if not retry:
                has_it()
                events.put({"type": "status", "phase": "started"})
            procs.append(proc)
            if cancelled.is_set():       # Stop came while it was launched, when there was nothing to signal yet
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGINT)
                proc.stdin.close()
                return
            proc.stdin.write(json.dumps(request))
            proc.stdin.close()
            try:
                if not retry:                    # a cold retry inherits the interjections already delivered
                    self.live.started(live)
            except (OSError, UnsafePath) as e:
                log(f"api: could not pass held messages to {model}: {e}")
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict) or ev.get("type") == "done":   # "done" is the supervisor's own word
                    continue
                if ev.get("type") == "turn_end":
                    answered.set()
                if ev.get("type") == "error":
                    errored.set()
                events.put(ev)

        cancelled = threading.Event()
        answered = threading.Event()
        errored = threading.Event()

        # A running cycle of this instance pauses for this reply, then resumes. Registered before the message is
        # accepted: a restart of the services sees it, or the client is told to try again.
        reply = Reply(model, "api")
        # A turn said aloud is a conversation aloud until it is answered, whether or not Talk holds one: a cycle goes on
        # beside it. Co-work let go of it as the request was sent, and its replies waited up to 133 s for the cycle's
        # settle (2026-12-23, #419). A registration of its own: the holds are the conversation's, not one turn's.
        # A typed reply in the apps too: 34 of 237 waited 10 s or more for a cycle to pause, up to 273 s (2026-12-30).
        # Only where its own code knows of it: until its template is updated (while it is idle), its cycle pauses.
        beside = voice or stream and channel == "web" and CYCLES_BESIDE_TYPED and runner.knows_beside(model)
        aloud = Reply(model, alongside.TALKING) if beside else contextlib.nullcontext()

        def let_go():
            try:
                reply.__exit__(None, None, None)
            finally:                             # left behind, cycles would go beside a reply long over
                aloud.__exit__(None, None, None)
        try:
            with core.admitting():
                aloud.__enter__()                # before the reply: a cycle that sees one alone pauses
                try:
                    reply.__enter__()
                except BaseException:
                    aloud.__exit__(None, None, None)
                    raise
        except BaseException as e:
            self.live.end(live)
            if isinstance(e, core.Restarting):
                return self._error(503, str(e), "server_error")
            raise
        if cowork:
            self.holds.end(talk_id)              # the request is said: what holds from here on is its reply
        try:
            ticket = self.reply_queue.join(model, title, talk_id)
        except BaseException:
            with contextlib.ExitStack() as out:  # each is done, whatever fails in another
                out.callback(let_go)
                out.callback(self.live.end, live)
                raise
        served = threading.Event()               # the handler is done: the answer is kept (rid) and sent

        def work():
            began = None
            try:
                def queued(ev: dict) -> None:   # the reply ahead of this one, in this thread or another
                    waits.mark(ev["phase"].removeprefix("waiting: ").replace("answering in", "another thread"))
                    events.put(ev)
                if not self.reply_queue.wait(model, ticket, cancelled, queued):
                    log_wait("left")
                    return
                waits.mark(None)
                b = busy_with(model)
                # This talk's warm-up never joins the reply queue. Warm.reply waits for it on the session lock.
                # Replies to other threads holding it together (run_lock shared), spoken or typed, are joined.
                own = f"api-warm:{talk_id} " if voice else f"api-warm:typed:{talk_id} "
                if b and not (warm and b.startswith(own)) and not (
                        b.startswith("api ") and runner.sharing(model)):
                    if not b.startswith(("talk", "api", MEASURING, *PAUSABLE)):
                        request_yield([model])          # anything else: ask it to wrap up
                    what = ("preparing a typed session" if b.startswith(runner.PREPARING_TYPED) else
                            "warming a voice session" if b.startswith("api-warm:") else
                            "in another conversation" if b.startswith(("talk", "api")) else
                            "pausing its cycle for you" if b.startswith(PAUSABLE) else
                            "measuring its last cycle; it lends itself to you" if b.startswith(MEASURING) else
                            "writing up an earlier conversation; it stops for you" if b.startswith("recover") else
                            "finishing a run")
                    events.put({"type": "status", "phase": f"waiting: {model} is {what} ({b})"})
                    while b := busy_with(model):
                        if (warm and b.startswith(own)) or (b.startswith("api ") and runner.sharing(model)):
                            break                       # replies of other threads took it meanwhile: join them
                        if b.startswith(runner.PREPARING_TYPED) and Handler.voice is not None:   # another conversation's
                            Handler.voice.stop_typed_preparations(model)
                        waits.mark(b)
                        if cancelled.is_set():          # the client left while waiting: never run it later
                            log_wait("left")
                            return
                        time.sleep(0.2)
                if cancelled.is_set():
                    log_wait("left")
                    return
                waits.mark("start-up")
                token = runner.refusal_reason.set("")
                try:
                    code, err = Warm.CLOSED, None
                    if voice:
                        began = datetime.now()
                    if warm:
                        code, err = self._warm_turn(model, talk_id, request, live, events, answered, errored, stops,
                                                    cancelled, started=has_it, pick=pick, timing=timing)
                    if code == Warm.CLOSED and not cancelled.is_set():
                        code = run_agent(model, "api", ["answer"], interactive=True, driver=driver, talk_id=talk_id,
                                         shared=True, **({"model": pick} if pick else {}))
                        err = None
                    reason = runner.refusal_reason.get()
                finally:
                    runner.refusal_reason.reset(token)
                if code == REFUSED:
                    events.put({"type": "error", "message": f"the supervisor refused to start {model}'s run"
                                + (f": {reason}" if reason else "")})
                elif not answered.is_set() and not errored.is_set() and not cancelled.is_set():
                    # Text alone may be narration or an unfinished answer. Keep the agent's own error if it gave one.
                    if err is None:
                        err = (procs[0].stderr.read() if procs and procs[0].stderr else "")[-800:].strip()
                    events.put({"type": "error", "interrupted": True, "message": f"{model} stopped without answering"
                                                           + (f" (exit {code})" if code is not None else "")
                                                           + (f": {err}" if err else "")})
            except Exception as e:   # surface, never hang the client
                events.put({"type": "error", "message": f"{type(e).__name__}: {e}"})
            finally:
                log_wait("never started")   # refused, or failed before its agent ran: what it waited for still counts
                try:
                    try:
                        self.conversations.replied(talk_id)   # while still registered: running or just ended, never between
                    except OSError as e:
                        log(f"api: {e}")
                finally:
                    try:
                        self.live.end(live)     # before "done": a message after this is the client's next request
                    except (OSError, UnsafePath) as e:
                        log(f"api: {e}")
                    finally:
                        try:
                            self.reply_queue.leave(model, ticket)
                            events.put({"type": "done"})
                            # A restart in this gap would lose an answer already given, and its client's retry would
                            # run it again. A moment: the handler only has the end of the answer left to write.
                            served.wait(SERVED_WAIT_S)
                        finally:
                            let_go()
                            if began is not None:
                                # The run and reply registration are gone, even after Stop. The answer has been sent.
                                from . import spoken_work
                                spoken_work.asked(model, talk_id, began)
                            if warm and voice and not cowork and request.get("answer"):
                                self._get_ready_again(model, talk_id, request, pick)

        try:
            threading.Thread(target=work, daemon=True).start()
        except BaseException:                    # no thread to let go of them
            with contextlib.ExitStack() as out:
                out.callback(let_go)
                out.callback(self.live.end, live)
                out.callback(self.reply_queue.leave, model, ticket)
                raise
        cid = f"chatcmpl-{uuid.uuid4().hex[:20]}"
        # Only the reply's last step is its answer. Text the model writes before calling a tool ("let me check my
        # notes…") is narration: it goes to reasoning_content with the tool activity, never into the reply — it
        # reached the operator's Telegram as if the instance had said it (wisp, 2026-10-14: 25 of 44 Telegram replies had
        # tool steps). So a step's text is held until the next event tells which it was.
        content, step, notes, error, ended, heard = [], [], [], None, None, 0
        tools_ran = interrupted = False
        spoken = stream and voice
        shown = stream and not voice and channel == "web" and LIVE_TEXT      # its text is sent as it comes
        interim = None                                   # Telegram's working lines (telegram.Interim), once one came
        called = False                                   # the model call that wrote `step` is over
        working = ""                                     # a working line not yet sent as its `said` event

        def event(**shaft_event) -> None:
            """A voice reply's own event, in a chunk of its own with an empty delta: OpenAI clients see nothing new. A
            step's text goes out at once as `draft` pieces (the app speaks them) and is still held in `step` as above;
            `step_end` then says whether it was the answer (its whole text also comes as `content`) or narration
            before a tool call (only reasoning). A typed stream gets none of them, except the web chat's, which gets
            the status events (waiting for another thread, started), `writing`, a step's text as it comes (`again`: what
            came was not the answer, SHAFT_LIVE_TEXT), `said`, a working line confirmed as narration (INTERIM_NOTE), whole, and `writes_tracked` and `wrote`, what each tool call wrote (its
            cards): every other client's successful typed stream is byte for byte what it was before voice and threads
            (test_voice_api, test_voice_session)."""
            if spoken or (stream and channel == "web"
                          and shaft_event.get("type") in ("status", "writing", "said", "writes_tracked", "wrote")):
                self.wfile.write(_chunk(cid, model, {}, shaft_event=shaft_event))

        def narrated() -> None:
            """The step's text was a working line, not the answer."""
            nonlocal step, working, interim
            event(type="step_end", answer=False)
            if shown:                            # before its lines below: cut off among them, it is not kept as an answer
                event(type="writing", text="", again=True)
            said, step = "".join(step).strip(), []
            if said:
                notes.append(f"{said}\n")
                working = said                   # its `said` event goes after the tool's own line, below
                if channel == "telegram" and not voice:
                    from . import telegram
                    interim = interim or telegram.Interim(model)
                    interim.add(said)
                if stream:
                    self.wfile.write(_chunk(cid, model, {"reasoning_content": f"{said}\n"}))

        try:
            if stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Shaft-Talk", talk_id)
                self.end_headers()
                self.wfile.write(_chunk(cid, model, {"role": "assistant", "content": ""}))
                self.wfile.flush()
            idle = 0
            while True:
                try:
                    ev = events.get(timeout=1)
                except queue.Empty:
                    if self._client_gone():         # noticed within a second, not on the next failed write
                        raise ConnectionResetError("client closed the connection")
                    idle += 1
                    if stream and idle % 10 == 0:
                        self.wfile.write(b": still working\n\n")   # keep-alive for proxies and clients
                        self.wfile.flush()
                    continue
                idle = 0
                t = ev["type"]
                timing.event(ev)
                if t == "status" and ev.get("phase") == "planned" and channel == "telegram":
                    from . import telegram
                    telegram._planned(model, ev.get("detail", ""))
                if t == "done":
                    break
                if t == "usage":                 # a model call is over: more text after it is another step's
                    called = True
                if t == "content":
                    if called and step:          # a repeated call is skipped and starts no tool: "I will look again" came
                        narrated()               # joined to the next step's answer (2026-12-30)
                        if working:
                            event(type="said", text=working)
                            working = ""
                    called = False
                    step.append(ev["text"])
                    if spoken:
                        event(type="draft", text=ev["text"])
                        self.wfile.flush()
                    elif shown:
                        event(type="writing", text=ev["text"])
                        self.wfile.flush()
                    continue
                if t in ("tool_start", "tool_end"):
                    tools_ran = True
                if t == "retry" and step:       # a call cut off at max_tokens is discarded and asked again (llm._answer):
                    event(type="step_end", answer=False)   # its text was never the answer, nor in the agent's record
                    if shown:
                        event(type="writing", text="", again=True)
                    step = []
                if t == "tool_start" and step:           # that step called tools: its text was narration
                    narrated()
                if t == "turn_end":
                    ended = ev
                    if step and ev.get("ended_by") not in (None, "answer"):   # said before a call that was not run: no answer
                        narrated()
                        if working:
                            event(type="said", text=working)
                            working = ""
                    if step:
                        event(type="step_end", answer=True)
                    content, step = step, []
                    if stream and content:
                        self.wfile.write(_chunk(cid, model, {"content": "".join(content)}))
                if t == "heard":
                    heard += 1
                if t == "error":
                    if error is None:          # later errors must not mask the cause
                        error = ev["message"]
                        interrupted = bool(ev.get("interrupted"))
                elif (n := _note(ev)) is not None:
                    notes.append(n)
                    if stream:
                        self.wfile.write(_chunk(cid, model, {"reasoning_content": n}))
                if t == "status":
                    event(type="status", phase=ev.get("phase", ""), detail=ev.get("detail") or "")
                elif t == "tool_start":
                    if working:                      # after both its activity lines: the relay saves all three at once
                        event(type="said", text=working)
                        working = ""
                    event(type="tool_start", name=ev["name"])
                elif t == "tool_end":
                    event(type="tool_end", name=ev["name"], ok=bool(ev["ok"]))
                    if "wrote" in ev and channel == "web":   # what the call wrote: the web chat's cards (_own_cards)
                        event(type="wrote", wrote=ev["wrote"])
                elif t == "writes_tracked" and channel == "web":
                    event(type="writes_tracked")
                if stream:
                    self.wfile.flush()
            if not content and step:                     # interrupted before a turn_end: the text so far
                event(type="step_end", answer=True)
                content = step
                if stream:
                    self.wfile.write(_chunk(cid, model, {"content": "".join(step)}))
            if not content and not error and ended and ended.get("ended_by") not in (None, "answer"):
                content = [no_answer(ended)]
                if spoken:            # the apps say aloud what is written as a draft, and not the answer after it
                    event(type="draft", text=content[0])
                    event(type="step_end", answer=True)
                if stream:
                    self.wfile.write(_chunk(cid, model, {"content": content[0]}))
            spent = self._timed(model, title, talk_id, channel, timing, answered=bool(content) and not error,
                                spoken=("cowork" if cowork else "talk") if voice else "")
            if error and content and channel != "web" and not spoken:
                # Clients that only read the answer must see that the partial text is incomplete.
                suffix = f"\n\n[error: {error}]"
                content.append(suffix)
                if stream:
                    self.wfile.write(_chunk(cid, model, {"content": suffix}))
            if stream:
                if error and not content:
                    self.wfile.write(_chunk(cid, model, {"content": f"[error: {error}]"}))
                # Only the web chat gets the breakdown.
                self.wfile.write(_chunk(cid, model, {}, "stop", interjections_heard=heard,
                                        **({"reply_error": {"message": error, "tools_ran": tools_ran,
                                                           **({"kind": "interrupted"} if interrupted else {})}}
                                           if error else {}),
                                        **({"timing": spent} if spent and channel == "web" else {}),
                                        **({"model_fallback": pick["fallback"]} if pick and pick.get("fallback") else {})))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            elif error and not content:
                self._error(502, error, "server_error")
            else:
                answer = {"id": cid, "object": "chat.completion", "created": int(time.time()), "model": model,
                          "choices": [{"index": 0, "finish_reason": "stop", "message": {
                              "role": "assistant", "content": "".join(content), "reasoning_content": "".join(notes)}}],
                          "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                          "interjections_heard": heard, "talk_id": talk_id}
                if rid:
                    try:
                        Handler.answered.put(model, rid, answer)   # made in the check above
                    except OSError as e:
                        log(f"api: {model}: request {rid}'s answer FAILED to be kept ({e}); asked again, it runs again")
                self._json(200, answer)
        except (BrokenPipeError, ConnectionResetError):
            cancelled.set()
            for stop in stops:                         # a warm turn: only this reply is stopped, its process stays
                stop()
            if procs and procs[0].poll() is None:      # the client left: stop the reply
                try:
                    os.killpg(procs[0].pid, signal.SIGINT)
                except OSError:
                    pass
        finally:
            served.set()
            if interim is not None:                    # its answer follows as a message of its own
                interim.close()


def serve() -> int:
    if not secrets_env().get("SHAFT_API_KEY"):
        print("no SHAFT_API_KEY in .env — run: shaft api on")
        return 2
    if not allowed_logins():
        print("no SHAFT_API_LOGINS — run: shaft api on (or shaft api on --local, without Tailscale)")
        return 2
    from .version import record_service
    record_service("api", {"port": PORT, "idle_minutes": IDLE_MINUTES})
    Handler.conversations = Conversations()
    Handler.live = Live()
    Handler.holds = TalkHolds(Handler.live.running)
    Handler.voice = VoiceSessions(Handler.conversations.is_open)
    stop_runs_on_signal()                        # stopped (launchd), it ends its replies' agents first (warm ones too)
    server = LocalServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True

    def janitor():
        while True:
            time.sleep(60)
            try:
                Handler.conversations.write_up_idle(lambda: Handler.live.running() | Handler.holds.ids())
            except Exception as e:
                log(f"api janitor: {e}")

    threading.Thread(target=janitor, daemon=True).start()
    log(f"api listening on 127.0.0.1:{PORT} (logins {sorted(allowed_logins())}, idle write-up {IDLE_MINUTES} min)")
    print(f"SHAFT API on http://127.0.0.1:{PORT}/v1 — {datetime.now():%H:%M}")
    server.serve_forever()
    return 0


# -- operator commands: shaft api on | off | status | key | serve ---------------------------
HTTPS_PORT, _ = knob(
    "SHAFT_API_HTTPS_PORT", "8443", port, "the API's https port on the tailnet (tailscale serve)",
    group="Ports and paths", services=("api",), web=False)


def _tailscale(*args: str) -> "subprocess.CompletedProcess":
    import shutil
    import subprocess
    from .codexcli import APP_FOLDERS

    exe = shutil.which("tailscale")
    if exe is None:
        candidates = [folder / "Tailscale.app/Contents/MacOS/Tailscale" for folder in APP_FOLDERS]
        exe = str(next((p for p in candidates if p.is_file() and os.access(p, os.X_OK)), candidates[0]))
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True)
    except FileNotFoundError:              # a local-only Mac (`--local`) may have no Tailscale: a failed call, no crash
        return subprocess.CompletedProcess([exe, *args], 127, stdout="", stderr=f"tailscale is not installed ({exe})")


def _outside_gui(r: "subprocess.CompletedProcess") -> bool:
    """The Mac app's CLI refuses to run outside the GUI session, as a launchd job is: it exits 0 and says so on stdout
    (web.tailnet_hosts). Nothing it was asked for happened."""
    return "Tailscale GUI" in r.stdout and "failed to start" in r.stdout


def _tailscale_status() -> dict | None:
    """Tailscale's status, None when it would not answer here (_outside_gui)."""
    r = _tailscale("status", "--json")
    if _outside_gui(r):
        return None
    return json.loads(r.stdout or "{}")


def tailnet_problem() -> str | None:
    """Why this Mac cannot join a tailnet right now, in words for the person at the Mac (the Mac app shows it as is):
    Tailscale missing, signed out or switched off. None when it looks fine, or when its status cannot be read at all
    (the callers' own checks then say what is missing)."""
    r = _tailscale("status", "--json")
    if r.returncode == 127:
        return "Tailscale is not installed on this Mac: install it from the Mac App Store, open it and sign in"
    if _outside_gui(r):
        return None
    try:
        state = json.loads(r.stdout or "{}").get("BackendState")
    except ValueError:
        return None
    if state in ("NeedsLogin", "NeedsMachineAuth"):
        return "Tailscale is not signed in: open Tailscale, log in, then try again"
    if state in ("Stopped", "NoState"):
        return "Tailscale is switched off: open Tailscale, turn it on, then try again"
    return None


say = core.say      # the terminal's wording, or (json_verb: the Mac app) the app's; core.app_wording sets which


def service_on(name: str, force: bool = False) -> int:
    """`autonomy.service(name, "on")` for a service conversations reply through (api, web, telegram): a running one is
    restarted, which cuts a reply still being written. So, as `shaft deploy` does, the restart is done under
    core.restart_barrier (messages sent during the restart are refused with "try again in a moment"). While an
    instance is replying or the API is still settling its reply (runner.reply_running), nothing is restarted.
    A quiet open conversation lasts SHAFT_IDLE_MINUTES after its last message. `force` (--force, the panels' Force)
    skips the replying check, never the barrier. A service that is not running yet has nothing to cut."""
    import contextlib
    from . import autonomy, runner
    with contextlib.ExitStack() as stack:
        if autonomy.running(name):
            try:
                stack.enter_context(core.restart_barrier())
            except TimeoutError as e:
                print(e)
                return 1
            for instance in [] if force else instance_names():
                if runner.reply_running(instance):
                    print(say(f"{instance} is replying in a conversation: try again when that reply finishes, or add "
                              f"--force (the reply is cut off)",
                              f"{instance} is replying in a conversation right now: try again when that reply "
                              f"finishes."))
                    return 1
        return autonomy.service(name, "on")


def restart(force: bool = False) -> int:
    """`shaft api restart`: restart the installed com.shaft.api in its current mode — tailnet, local or both, as `api on`
    left it. It never runs `tailscale serve` and changes no login and no key, so a local-only Mac's restart needs no
    Tailscale and a restart never exposes the API on the tailnet. Under the same barrier as `api on` (service_on): while
    an instance is replying, nothing is restarted unless forced. Not installed: refused, naming the verb that installs
    it."""
    from . import autonomy
    if not autonomy.installed("api"):
        print(say("the api service is not installed: run shaft api on (or shaft api on --local) first",
                  "The API service is not installed on this Mac, so there is nothing to restart."))
        return 1
    if service_on("api", force):
        return 1
    log("api restarted in its current mode (no tailscale serve; logins and keys unchanged)")
    print("API restarted")
    return 0


def json_verb(fn) -> int:
    """Run a CLI verb with its prints captured and answer with one JSON line, the Mac app's contract: {"ok": true} (exit
    0) or {"ok": false, "error": <what the verb said>} (exit 1); a crash is an error too, never a traceback."""
    import contextlib
    import io
    out, err = io.StringIO(), io.StringIO()
    try:
        with core.app_wording(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fn()
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e) or type(e).__name__}))
        return 1
    said = " ".join(t for t in (err.getvalue().strip(), out.getvalue().strip()) if t)
    if code:
        print(json.dumps({"ok": False, "error": said or f"exit {code}"}))
        return 1
    print(json.dumps({"ok": True}))
    return 0


def url() -> str:
    st = _tailscale_status()
    if st is None:
        return "(the tailnet address is not available from this session)"
    host = (st.get("Self", {}).get("DNSName") or "").rstrip(".")
    return f"https://{host}:{HTTPS_PORT}/v1" if host else "(tailscale is not running)"


LOCAL_LOGIN = "operator@local"   # the login `shaft api on --local` allows: the Mac app's devices act as it on loopback


def _add_login(login: str) -> None:
    """Merge `login` into SHAFT_API_LOGINS (kept in order, once): a later Tailscale install adds its login next to the
    local one, and a local install keeps the tailnet's."""
    raw = secrets_env().get("SHAFT_API_LOGINS", "")
    logins = [x.strip() for x in raw.split(",") if x.strip()]
    if login.lower() not in {x.lower() for x in logins}:
        set_secret_env("SHAFT_API_LOGINS", ",".join([*logins, login]))


def command(action: str, local: bool = False, as_json: bool = False, force: bool = False) -> int:
    """`shaft api on` creates the keys (SHAFT_API_KEY, SHAFT_INBOX_KEY) if missing, adds your Tailscale login to
    SHAFT_API_LOGINS when it has no tailnet login yet, installs the service and exposes it with `tailscale serve`. `shaft api on --local` does the same
    without Tailscale: it adds LOCAL_LOGIN instead and exposes nothing (the Mac app on this Mac pairs with
    `shaft web pair --local`). Logins are merged, never replaced. `on --json` (the Mac app's "Use SHAFT from iPhone, iPad or Android")
    answers with one JSON line instead of the prose. `shaft api restart` restarts the installed service as it is
    (restart())."""
    from . import autonomy
    if as_json:
        if action not in ("on", "restart"):
            print(f"--json goes with on or restart, not {action}", file=sys.stderr)
            return 2
        return json_verb(lambda: command(action, local, force=force))
    if local and action != "on":
        print(f"--local goes with on only (shaft api on --local), not {action}", file=sys.stderr)
        return 2
    if action == "serve":
        return serve()
    if action == "restart":
        return restart(force)
    if action == "key":
        key = secrets_env().get("SHAFT_API_KEY")
        print(key or "no key yet — run: shaft api on")
        return 0 if key else 1
    if action == "inbox-key":
        key = secrets_env().get("SHAFT_INBOX_KEY")
        if not key:
            key = "sk-shaft-inbox-" + secrets.token_urlsafe(32)
            set_secret_env("SHAFT_INBOX_KEY", key)
            log("api: inbox key created")
        print(key)
        print(f"  POST {url().removesuffix('/v1')}/v1/inbox/<instance>   (Authorization: Bearer <this key>)\n"
              f"  JSON {{\"text\": \"…\", \"source\": \"phone\", \"wake\": true}} or any body (a webhook's), "
              f"source from X-Shaft-Source", file=sys.stderr)
        return 0
    if action == "on":
        env = secrets_env()
        if not env.get("SHAFT_API_KEY"):
            set_secret_env("SHAFT_API_KEY", "sk-shaft-" + secrets.token_urlsafe(32))
        if not env.get("SHAFT_INBOX_KEY"):
            set_secret_env("SHAFT_INBOX_KEY", "sk-shaft-inbox-" + secrets.token_urlsafe(32))
        if local:
            _add_login(LOCAL_LOGIN)
            if service_on("api", force):
                return 1
            log(f"api on, local only: 127.0.0.1:{PORT} (logins {sorted(allowed_logins())}; no tailscale serve)")
            print(say(f"\nSHAFT API running on this Mac only (127.0.0.1:{PORT}, not exposed: no Tailscale)\n"
                      f"  allowed: {', '.join(sorted(allowed_logins()))}\n"
                      f"  next: shaft web on --local, then shaft web pair --local --name <this mac>",
                      f"API running on this Mac only (127.0.0.1:{PORT}, not on any network)"))
            return 0
        if problem := tailnet_problem():
            print(problem)
            return 1
        # The tailnet login is added once, when the list has none yet (a fresh install, or a local-only Mac getting
        # Tailscale): an existing install keeps the logins it has, and whoever is logged in to Tailscale now is never
        # added silently next to them (`shaft api on` rerun under another Tailscale account).
        if not allowed_logins() - {LOCAL_LOGIN}:
            st = _tailscale_status() or {}
            me = st.get("User", {}).get(str(st.get("Self", {}).get("UserID")), {}).get("LoginName")
            if not me:
                print(say("cannot read your Tailscale login (is Tailscale running?)",
                          "Tailscale did not say who is logged in: open the Tailscale app, make sure you are logged "
                          "in, then Try again."))
                return 1
            _add_login(me)
        was_running = autonomy.running("api")
        if service_on("api", force):
            return 1
        r = _tailscale("serve", "--bg", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{PORT}")
        if _outside_gui(r):
            if was_running:       # the existing mapping stays in place on a restart
                log("api restarted; tailscale serve left as it was (its CLI refuses to run outside the GUI session)")
                print("API restarted; tailscale serve left as it was (its CLI refuses to run outside the GUI session)")
                return 0
            message = say(
                "API started but is not exposed on the tailnet because Tailscale's CLI refuses to run "
                "outside the GUI session; run shaft api on in a terminal of the logged-in session.",
                "The API started but is not on your tailnet yet: Tailscale did not answer from this session. Open the "
                "Tailscale app, make sure you are logged in, then Try again.")
            print(message, file=sys.stderr)
            log(message)
            return 1
        if r.returncode != 0:
            print(say(f"tailscale serve failed: {(r.stderr or r.stdout).strip()}",
                      f"Tailscale could not put SHAFT on your tailnet: {(r.stderr or r.stdout).strip()}"))
            return 1
        log(f"api exposed on the tailnet at {url()} (tailscale serve, tailnet only)")
        print(f"\nSHAFT API (tailnet only): {url()}\n  models: {', '.join(instance_names())}\n"
              f"  key:    shaft api key   (prints it here, in your terminal)\n"
              f"  allowed tailnet user(s): {', '.join(sorted(allowed_logins())) or secrets_env().get('SHAFT_API_LOGINS')}")
        return 0
    if action == "off":
        _tailscale("serve", f"--https={HTTPS_PORT}", "off")
        autonomy.service("api", "off")
        print("SHAFT API removed from the tailnet and stopped")
        return 0
    autonomy.service("api", "status")
    print(_tailscale("serve", "status").stdout.strip())
    print(f"endpoint: {url()}  ·  allowed: {', '.join(sorted(allowed_logins())) or '(none)'}")
    print(f"inbox doorbell: {url()}/inbox/<instance>  ·  key: shaft api inbox-key  ·  "
          f"{INBOX_PER_HOUR} messages and {INBOX_WAKES_PER_HOUR} wakes per instance per hour")
    return 0

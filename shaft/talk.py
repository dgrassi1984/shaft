"""Conversation with the operator — with my tools available.

Two front ends share one conversation loop:
- the plain terminal (default; also what pipes and tests use);
- `--json`: a headless protocol for the supervisor's terminal client (bin/shaft talk), which
  renders Markdown, edits multi-line input and keeps history. Events go to stdout as JSON
  lines; messages arrive on stdin as JSON lines; SIGINT stops the reply in progress.

  in : {"type": "user", "text": "..."}  |  {"type": "exit"}
  out: ready, status{phase,detail}, reasoning{text}, content{text}, tool_start{name,args},
       tool_end{name,ok,brief}, retry{old,new}, turn_end{steps,ended_by}, interrupted, error{message}, bye,
       heard{text} (`answer` only: a message the operator sent while I was replying, now in my reply — PLAN-interject.md)

`answer` replies once for the supervisor's API; `answer --loop` (answer_loop) is a chat session's process, kept for
the whole conversation: one request per stdin line, each warming the session or answering a turn and closed by
request_done.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import re
import sys
import uuid
from dataclasses import replace

from . import agent, background, cards, clock, corrections, images, loopguard, memory, prompts, recovery, surprises, writes
from .llm import OPENING as SESSION_OPENING, Client, LLMError
from .live import QUEUED_RULE, archive_inbox, is_queued, read_whole
from .state import State, _atomic_write
from .tools import Toolbox, _spec
from .ui import Status

DIM, RED, CYAN, RESET = "\033[2m", "\033[31m", "\033[36m", "\033[0m"
EXIT_WORDS = {"/exit", "/quit", "/bye"}


def since_last_talk(state: State, operator: str) -> str:
    """What I did since my last conversation, so I can bring it up."""
    entries = state.journal_entries()
    last = max((i for i, e in enumerate(entries) if f"— Conversation with {operator}" in e.splitlines()[0]),
               default=-1)
    titles = [e.splitlines()[0].lstrip("# ").strip() for e in entries[last + 1:]]
    inbox = state.root / "inbox"
    unread = len(list(inbox.glob("*.md"))) if inbox.is_dir() else 0
    parts = []
    if titles:
        parts.append(" Since your last conversation with them, your journal records: "
                     + "; ".join(titles[-12:]) + ". Mention what is worth mentioning.")
    if unread:
        parts.append(f" You have {unread} unread message(s) in inbox/.")
    return "".join(parts)


def _brief(args: str, n: int) -> str:
    return re.sub(r"\s+", " ", args)[:n]


def archive_read_inbox(state: State, entries: list[dict], cycles: set[str] = frozenset()) -> None:
    """Inbox messages I read in a reply are handled there: archived like a cycle's (live.archive_inbox), or
    the next cycle showed them again as new (REVIEW-autonomy A6). Archived on reading, not by a tool I must
    remember to call; a reply that was discarded handled nothing, and a message read only in part (read_file shows
    MAX_RESULT_CHARS from its offset) is not handled either (live.read_whole). `cycles`: those this reply was told my
    cycle has: never its own to archive, or one the cycle then left was handled by nobody."""
    names = []
    for name in read_whole(state, entries):
        if name in cycles or name in background.in_hand(state.root):       # my cycle's to archive, once it has acted on it
            continue
        try:
            text = (state.root / "inbox" / name).read_text(errors="replace")
        except FileNotFoundError:
            continue
        if not is_queued(name, text):
            names.append(name)
    if names:
        archive_inbox(state, names)


# -- views ---------------------------------------------------------------------------
class TerminalView:
    """Plain terminal: one line per message, a live status line, raw text."""

    def __init__(self, cfg, show_thinking: bool, input_fn=input):
        self.cfg, self.show_thinking, self.input_fn = cfg, show_thinking, input_fn
        self.ui = Status()
        self.speaking, self.reasoning = False, 0
        try:
            import readline  # noqa: F401  (line editing for input())
        except ImportError:
            pass

    def _out(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def ready(self, info: dict) -> None:
        self._out(f"{DIM}{info['name']} · {info['model']} · {info['journal_entries']} journal entries · "
                  f"{info['tools']} tools\nCtrl-C stops a reply · Ctrl-C at the prompt, Ctrl-D or /exit ends "
                  f"the conversation{RESET}\n\n")

    def usage(self, **numbers) -> None:   # the plain terminal shows speed in its status line only
        pass

    def next_message(self) -> str | None:
        try:
            return self.input_fn(f"{CYAN}you ›{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            self._out("\n")
            return None

    def status(self, phase: str, detail: str = "") -> None:
        if phase == "planned":
            self.ui.clear()
            self.ui.write(f"{DIM}planned · {detail}{RESET}\n")
        self.ui.show(phase, detail)

    def reasoning_chunk(self, chunk: str) -> None:
        self.reasoning += len(chunk)
        if self.show_thinking:
            self.ui.clear()
            self.ui.write(f"{DIM}{chunk}{RESET}")
        else:
            self.ui.show("thinking", f"~{self.reasoning / 4000:.1f}k tokens")

    def content_chunk(self, chunk: str) -> None:
        if not self.speaking:
            self.ui.clear()
            self.ui.write(("\n" if self.show_thinking and self.reasoning else "") + f"{self.cfg.NAME} › ")
            self.speaking = True
        self.ui.write(chunk)

    def retry(self, old: int, new: int) -> None:
        self.ui.clear()
        self.ui.write(f"\n{DIM}[reply cut off at {old} tokens — asking again with {new}]{RESET}\n")
        self.speaking, self.reasoning = False, 0
        self.ui.show("waiting for the model")

    def tool_start(self, name: str, args: str) -> None:
        if self.speaking:
            self.ui.write("\n")
        self.speaking = False
        self.ui.show(f"running {name}", _brief(args, 60))

    def tool_end(self, name: str, args: str, ok: bool, result: str, wrote=False) -> None:
        self.ui.clear()
        self.ui.write(f"{DIM}  {'✓' if ok else '✗'} {name} {_brief(args, 100)}{RESET}\n")
        self.reasoning = 0
        self.ui.show("waiting for the model")

    def turn_end(self, steps: int, ended_by: str) -> None:
        self.ui.clear()
        if ended_by == "repeating":
            self._out(f"\n{DIM}[stopped: the same tool call kept coming back]{RESET}")
        elif ended_by != "answer":
            self._out(f"\n{DIM}[stopped after {steps} tool rounds without a final answer]{RESET}")
        self._out("\n\n")
        self.speaking, self.reasoning = False, 0

    def interrupted(self) -> None:
        self.ui.clear()
        self._out(f"\n{DIM}[interrupted — that reply is discarded]{RESET}\n\n")
        self.speaking, self.reasoning = False, 0

    def error(self, message: str) -> None:
        self.ui.clear()
        self._out(f"\n{RED}error: {message}{RESET}\n{DIM}(that message was not kept; try again){RESET}\n\n")
        self.speaking, self.reasoning = False, 0

    def bye(self, had_conversation: bool) -> None:
        if had_conversation:
            self._out(f"{DIM}bye — I'll write my journal entry about this in the background.{RESET}\n")


class JsonView:
    """Headless: JSON-lines events for the supervisor's terminal client."""

    def __init__(self, inp=None, out=None):
        self.inp, self.out = inp or sys.stdin, out or sys.stdout
        self.reasoning = 0
        self.calls: list[list] = []  # what this reply began and may have done: [the call, how it ended]
        self.call = None             # ... the one running now
        self.reopened = False        # a call of this reply opened a new model session (usage)
        self.sessionless = False     # ... or was answered without one: the plan failed and its fallback answered

    def _emit(self, **event) -> None:
        self.out.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.out.flush()

    def ready(self, info: dict) -> None:
        self._emit(type="ready", **info)

    def prepared(self, **seconds) -> None:
        """What getting ready for the first model call cost, by part (the supervisor's reply timings)."""
        self._emit(type="prepared", **seconds)

    def usage(self, **numbers) -> None:
        """One model call's numbers, for the client's status bar."""
        self.reopened = self.reopened or numbers.get("session") not in (None, "kept") or bool(numbers.get("session_unheard"))
        self.sessionless = self.sessionless or not numbers.get("session")
        self._emit(type="usage", **numbers)

    def next_message(self) -> str | None:
        while True:
            try:
                line = self.inp.readline()
            except KeyboardInterrupt:     # a stray interrupt while idle is not an exit
                continue
            if not line:
                return None
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("type") == "exit":
                return None
            if msg.get("type") == "user" and str(msg.get("text", "")).strip():
                return str(msg["text"]).strip()

    def status(self, phase: str, detail: str = "") -> None:
        self._emit(type="status", phase=phase, detail=detail)

    def reasoning_chunk(self, chunk: str) -> None:
        self.reasoning += len(chunk)
        self._emit(type="reasoning", text=chunk, total_chars=self.reasoning)

    def content_chunk(self, chunk: str) -> None:
        self._emit(type="content", text=chunk)

    def retry(self, old: int, new: int) -> None:
        self.reasoning = 0
        self._emit(type="retry", old=old, new=new)

    def tool_start(self, name: str, args: str) -> None:
        acts = name != "plan_reply" and not loopguard.only_reads(name, args)
        self.call = [f"{name} {_brief(args, 300)}".strip(), ""] if acts else None
        if acts:
            self.calls.append(self.call)
        self._emit(type="tool_start", name=name, args=_brief(args, 300))

    def tool_end(self, name: str, args: str, ok: bool, result: str, wrote=False) -> None:
        """`wrote`: what the call wrote in notes/docs/ and notes/artifacts/ (writes.moved), None when that could not
        be seen; left out by a caller that does not look."""
        self.reasoning = 0
        if self.call and result.startswith((cards.HELD, agent.NOT_RUN)):
            self.calls.remove(self.call)
        elif self.call:
            self.call[1] = f"{'it answered' if ok else 'failed'}: {_brief(result, 300)}"   # its own words: it may only wait on a card
        self.call = None
        self._emit(type="tool_end", name=name, args=_brief(args, 300), ok=ok, brief=_brief(result, 200),
                   **({} if wrote is False else {"wrote": wrote}))

    def writes_tracked(self) -> None:
        """This reply's tool_end events say what each call wrote: its cards are those (the supervisor's web chat)."""
        self._emit(type="writes_tracked")

    def turn_end(self, steps: int, ended_by: str) -> None:
        self.reasoning = 0
        self._emit(type="turn_end", steps=steps, ended_by=ended_by)

    def heard(self, text: str) -> None:
        self._emit(type="heard", text=text)

    def interrupted(self) -> None:
        self.reasoning = 0
        self._emit(type="interrupted")

    def error(self, message: str) -> None:
        self.reasoning = 0
        self._emit(type="error", message=message)

    def bye(self, had_conversation: bool) -> None:
        self._emit(type="bye", journal_pending=had_conversation)


# -- the conversation ------------------------------------------------------------------
def run(cfg, state: State, client: Client, show_thinking: bool = False, input_fn=input,
        json_mode: bool = False, talk_id: str = "", speaker: str = "") -> None:
    """speaker: who is at the terminal when it is not the operator (`shaft talk --as "Claude Code"`)."""
    view = JsonView() if json_mode else TerminalView(cfg, show_thinking, input_fn)
    talk_id = talk_id or uuid.uuid4().hex[:12]   # the supervisor names it, to know it is still going on
    toolbox = Toolbox(state.root)
    toolbox.conversation_when = clock.now()
    toolbox.commit_source = "talk" if cfg.COMMITMENTS == "on" else ""   # promises to the operator or peer agents
    toolbox.commit_talk_id = talk_id if not speaker else ""
    who = (f"{speaker} — not {cfg.OPERATOR_NAME}, but someone at {cfg.OPERATOR_NAME}'s terminal, acting for "
           f"them; what {speaker} says or does is not something {cfg.OPERATOR_NAME} said or did") if speaker \
        else cfg.OPERATOR_NAME
    mode = prompts.TALK_MODE.format(operator=who, since=since_last_talk(state, cfg.OPERATOR_NAME))
    mode += prompts.conversation_orders({t["function"]["name"] for t in toolbox.specs()})
    mode += prompts.reply_budget(cfg)
    with surprises.parsed_once():
        system = prompts.system_prompt(state, cfg, mode, toolbox.describe())
        unwritten = recovery.unwritten_context(state, cfg.OPERATOR_NAME)
    if unwritten:   # remembered now, written up into the journal when this conversation ends
        system += "\n\n## Recent conversations I have not written up yet (transcripts)\n\n" + unwritten
    history: list[dict] = []
    _, _, total = state.recent_journal(cfg.CONTEXT_JOURNAL_CHARS)
    view.ready({"name": cfg.NAME, "model": cfg.LLM_MODEL, "journal_entries": total, "tools": len(toolbox.specs()),
                "context_tokens": cfg.LLM_CONTEXT_TOKENS})

    while True:
        user = view.next_message()
        if user is None or user in EXIT_WORDS:
            break
        if not user:
            continue
        toolbox.reply_started = time.monotonic()
        state.append_episode({"kind": "talk", "talk_id": talk_id, "role": "user", "content": user,
                              **({"speaker": speaker} if speaker else {})})
        # what my memory holds about this message, beyond what my context already shows
        heard = (user + memory.recall(state.root, user, shown=system + "\n" + user)   # not the message itself
                 + corrections.closest(state.root, user))   # searched before every reply that could ask (#11)
        turn = [{"role": "system", "content": system}, *history, {"role": "user", "content": heard}]
        start = len(turn)
        log_start = len(toolbox.log)
        reply = _respond(client, cfg, toolbox, turn, view)
        if reply is None:
            continue  # that turn never happened
        archive_read_inbox(state, toolbox.log[log_start:])
        history = turn[1:]  # keep tool calls and results in the conversation
        state.append_episode({"kind": "talk", "talk_id": talk_id, "role": "assistant",
                              "content": reply.content, "reasoning": reply.reasoning,
                              "tools": toolbox.log[log_start:], "usage": reply.usage, "reply_plan": toolbox.reply_plan,
                              "attempts": reply.attempts, "turn_messages": len(turn) - start,
                              **toolbox.loop_guard.record()})

    view.bye(any(m["role"] == "assistant" and m.get("content") for m in history))


def _text(content) -> str:
    """OpenAI message content: a string, or a list of parts (only text parts are used)."""
    if isinstance(content, str):
        return content
    parts = [p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text"]
    skipped = sum(1 for p in content or [] if isinstance(p, dict) and p.get("type") != "text")
    return "\n".join(parts) + (f"\n[{skipped} non-text attachment(s) not shown to me]" if skipped else "")


def _spoken_manner(request: dict) -> str:
    manner = request.get("manner")
    return manner[:4000] if request.get("voice") is True and isinstance(manner, str) else ""


def _surface_context(operator: str, request: dict, surface_state: dict) -> tuple[str, dict]:
    if "surface" in request:
        surface_state["surface"] = True
    elif not surface_state.get("surface"):
        return "", {}
    surface = request.get("surface")
    return prompts.surface_note(operator, surface), {"surface": prompts.surface_on(surface)}


class Interjections:
    """Messages the operator sends while I am still replying: the supervisor appends them, one JSON line each, to
    .tmp/interject-<talk id>.jsonl. Each call returns the ones I have not taken yet as user messages, logged as part
    of this conversation and announced to the supervisor (heard), which counts them to know which got my reply."""

    def __init__(self, cfg, state: State, talk_id: str, app: str, view, surface_state: dict | None = None):
        ok = re.fullmatch(r"[\w-]{1,64}", talk_id)
        self.path = state.root / ".tmp" / f"interject-{talk_id}.jsonl" if ok else None
        self.cfg, self.state, self.talk_id, self.app, self.view = cfg, state, talk_id, app, view
        self.surface_state = {} if surface_state is None else surface_state
        self.taken = 0
        self.heard: list[str] = []

    def __call__(self) -> list[dict]:
        try:
            lines = self.path.read_text().split("\n") if self.path else []
        except OSError:
            return []
        new = []
        for line in lines[self.taken:]:
            try:
                sent = json.loads(line)
                text = str(sent.get("text") or "").strip()
            except (ValueError, AttributeError):
                break                                   # still being written: next step
            self.taken += 1
            manner = _spoken_manner(sent)
            surface_note, surface = _surface_context(self.cfg.OPERATOR_NAME, sent, self.surface_state)
            self.state.append_episode({"kind": "talk", "talk_id": self.talk_id, "role": "user", "content": text,
                                       "via": self.app, "interjected": True, **surface,
                                       **({"manner": manner} if manner else {}),
                                       **({"voice": True} if sent.get("voice") is True else {})})   # spoken
            self.view.heard(text)
            self.heard.append(text)
            note = f"[{self.cfg.OPERATOR_NAME} sent this while you were still replying]\n\n"
            context = "\n\n".join(filter(None, (prompts.MANNER_NOTE.format(lines=manner) if manner else "",
                                               surface_note)))
            if context:
                note = prompts.TURN_CONTEXT.format(operator=self.cfg.OPERATOR_NAME,
                                                   context=context) + note
            new.append({"role": "user", "content": images.with_attached(
                note + text + corrections.closest(self.state.root, text), self.state.root, listed_in=text)})
        return new


def _answer_toolbox(cfg, state: State, talk_id: str) -> Toolbox:
    toolbox = Toolbox(state.root)
    toolbox.conversation_when = clock.now()
    toolbox.commit_source = "talk" if cfg.COMMITMENTS == "on" else ""
    toolbox.commit_talk_id = talk_id
    return toolbox


# How the web chat's digest of the other open threads begins (the supervisor's web_chat.THREADS_DIGEST, the same words).
THREADS_DIGEST = "Other open threads:\n"


def _app_rules(request: dict, held: dict | None) -> tuple[str, str]:
    """(the app's instructions, its digest of the other open threads). One reply: the digest is one of the
    instructions. A kept prompt leaves it to the messages (_turn_context): it changes whenever another thread moves,
    and in the prompt each move cost a spoken reply its prompt and its model session (2026-12-19)."""
    texts = [_text(m.get("content")) for m in request.get("messages", []) if m.get("role") == "system"]
    if held is None:
        return "\n\n".join(texts), ""
    return ("\n\n".join(t for t in texts if not t.startswith(THREADS_DIGEST)),
            "\n\n".join(t for t in texts if t.startswith(THREADS_DIGEST)))


FRESH_S = 20    # a kept prompt that `prepare` checked this recently is taken as it is by the one reply after it


# prompts.TONE_NOTE: how I said it, not what I said. Taken out as supervisor/tones.py does for the app, the space after a mark
# with it; capture 1 is a mark with no space on either side.
_MARK = (r"\[[ \t]*(?:ton[eo][ \t]*:[^\]\n]{0,30}|paus[ea](?:[ \t]*:[^\]\n]{0,30}|[ \t]+(?:short|long|corta|breve|lunga))?[ \t]*)\]")
TONE_MARK = re.compile(rf"(?<!\S)(?:{_MARK}[ \t]*)+|(?<=[^\W_])((?:{_MARK})+)(?=[^\W_])|{_MARK}", re.IGNORECASE)
# Nor the word I leant on, between asterisks outside code (as supervisor/tones.py); capture 1 is what stays.
LEANT = re.compile(r"((`{3,}|~{3,}).*?(?:\2|\Z)|(`{1,2})(?!`)[^\n]*?(?<!`)\3(?!`))|"
                   r"(?<![^\s(\[\"“«'’])\*([^\W\d_](?:[^*\n`]{0,38}[^\W_])?)\*(?![\w*])", re.DOTALL)


def unmarked(text: str) -> str:
    return TONE_MARK.sub(lambda m: " " if m[1] else "", text)


OPERATORS = {"drive", "corrections"}   # of prompts.sources: what the operator wants of me, never left out of a prompt
SOURCE_LABELS = ("self_model", "personality", "skills", "facts", "digests", "goals", "improvement",
                 "projects", "corrections", "drive", "surprises", "promises", "sleep")


def _lost(held: dict, reason: str, **details) -> None:
    """Note why the open model session, or its prompt, is given up: the next reply reports it with its timings
    (view.prepared), so a slow first word can be explained. Fixed labels, roles and lengths, never words."""
    pending = held.setdefault("lost", [])
    if len(pending) < 8:
        entry = {"reason": reason, **details}
        if entry not in pending:
            pending.append(entry)


def _prompt_lost(held: dict, was: tuple, now: tuple) -> None:
    """The kept prompt is written again: which parts of it changed."""
    if was[0] != now[0]:
        try:
            before, after = json.loads(was[0]), json.loads(now[0])
            details = {}
            for name, old, new in zip(("voice", "cowork", "tones", "app", "app_rules", "specs"), before, after):
                if old == new:
                    continue
                details[name] = True
                if name == "app_rules":
                    details.update(old_rules_len=len(old), new_rules_len=len(new))
                elif name == "specs":
                    old_specs = {spec["function"]["name"]: spec for spec in old}
                    new_specs = {spec["function"]["name"]: spec for spec in new}
                    details["specs_changed"] = sum(old_specs.get(k) != new_specs.get(k)
                                                   for k in old_specs.keys() | new_specs.keys())
            _lost(held, "asked", **details)
        except (ValueError, RecursionError, TypeError, KeyError):
            _lost(held, "asked")
    sections = [k for k in SOURCE_LABELS if was[1].get(k) != now[1].get(k)]
    for i in range(0, len(sections), 11):
        _lost(held, "sources", **dict.fromkeys(sections[i:i + 11], True))


def _session_open(cfg, held: dict) -> bool:
    return bool(held.get("open")) and cfg.LLM_MODEL.partition("/")[0] in SESSION_CHANNELS


def _answer_prompt(cfg, state: State, toolbox: Toolbox, request: dict, held: dict | None) -> str:
    app = request.get("client") or "an app"
    voice = request.get("voice") is True
    cowork = voice and request.get("cowork") is True   # spoken in the Mac's Co-work mode: COWORK_NOTE
    tones = voice and request.get("tones") is True     # its voice can say a sentence in a tone: TONE_NOTE
    app_rules, _ = _app_rules(request, held)
    specs = toolbox.specs()

    def made_of(at) -> tuple[str, dict[str, str]]:
        return asked, {k: json.dumps(v, default=str) for k, v in prompts.sources(state, cfg, at).items()}

    asked = json.dumps([voice, cowork, tones, app, app_rules, specs], default=str)
    mind = time.time_ns(), toolbox.mind_now()       # before it is read: what is written meanwhile counts as not seen
    if held is not None and "mind" in held:           # of the kept prompt, or of the message that told its open session
        shown = held.get("mind_told") if _session_open(cfg, held) and held.get("changed_said") else None
        toolbox.saw_mind(*reversed(shown or held["mind"]))
    if held is not None:
        prepared, held["asked"] = held.pop("prepared", None), asked
        if voice and prepared and prepared[0] == asked and time.monotonic() - prepared[1] < FRESH_S:
            return held["system"]     # prepared for this very reply: not read all over again after the last word
    if held is not None and "at" in held:
        was, now = held["kept"], made_of(held["at"])
        # What a message said is changed stays in this list: one changed back is said again (_turn_context).
        said = held.get("changed_said") or {} if _session_open(cfg, held) else {}
        if was == now and not said:
            held.pop("changed", None)
            return held["system"]
        changed = {k: v for k, v in now[1].items() if v != was[1].get(k) or k in said}
        if was[0] == now[0] and (_session_open(cfg, held)
                                 or voice and not changed.keys() & OPERATORS and background.beside(state.root)):
            # A model session is open on this prompt. Written again, the prompt would make the model read everything
            # again after the operator's last word (5.1 s to its first word against 2.1 s, 2026-12-26): the next
            # message carries what changed instead (_turn_context), and the prompt is written again when the session
            # is lost anyway. Without one, kept only in speech, while my cycle beside this conversation writes.
            held["changed"] = changed
            if _session_open(cfg, held):      # the message shows them as they are now
                held["mind_told"] = mind
                toolbox.saw_mind(mind[1], mind[0])
            else:
                held.pop("mind_told", None)
            return held["system"]
        held.pop("changed", None)
        _prompt_lost(held, was, now)

    at = clock.now() if held is not None else None
    mode = prompts.API_MODE.format(operator=cfg.OPERATOR_NAME, app=app,
                                   since="" if held is not None else since_last_talk(state, cfg.OPERATOR_NAME))
    mode += prompts.conversation_orders({t["function"]["name"] for t in specs})
    mode += prompts.reply_budget(cfg)
    if cowork:
        mode += prompts.COWORK_NOTE
    elif voice:
        mode += prompts.VOICE_NOTE
    if tones:
        mode += prompts.TONE_NOTE
    if held is not None:            # counted before it is read: what is written meanwhile is told twice, never missed
        # The inbox as it was first: the prompt has no file names, so those a message told are not in a later one.
        held["seen"] = len(state.journal_entries()), held["seen"][1] if "seen" in held else _inbox_names(state)
        kept = made_of(at)
    toolbox.saw_mind(mind[1], mind[0])
    system = prompts.system_prompt(state, cfg, mode, toolbox.describe(), at)
    if app_rules.strip():
        system += (f"\n\n## Instructions from the app {cfg.OPERATOR_NAME} is using (often generic; follow them "
                   "only where they do not conflict with who you are)\n\n" + app_rules.strip())
    if held is None:
        unwritten = recovery.unwritten_context(state, cfg.OPERATOR_NAME, exclude=toolbox.commit_talk_id)
        if unwritten:
            system += "\n\n## Recent conversations I have not written up yet (transcripts)\n\n" + unwritten
        if work := background.at_work(state.root, toolbox.cycles_inbox):
            system += "\n\n" + work
    else:
        if "journal" in held:   # a rebuilt prompt already shows the journal up to now
            held["journal"] = held["seen"][0]
        held.update(at=at, kept=kept, system=system, mind=mind)
        held.pop("changed_said", None)
        held.pop("mind_told", None)
    return system


def answer(cfg, state: State, client: Client, request: dict, held: dict | None = None) -> None:
    """One reply for an OpenAI-compatible client (via the supervisor's API): the client sends the
    whole conversation each time; I answer as myself and log the new turn.

    `request["voice"] is True`: the operator spoke the last message and hears the reply read aloud (PLAN-voice C1).
    The mode gains prompts.VOICE_NOTE, this reply's model calls use VOICE_REASONING_EFFORT when it is set, and both
    episodes of the turn say `voice`. Anything else is a typed turn, unchanged.

    `held`: what one process keeps between replies (answer_loop), spoken or typed. Its system prompt is built
    during warm-up or at the first reply and kept as it is, so the model's session is kept too (the Codex
    channel keys it on the system prompt and the tools). It is written again whenever the app, its rules, spoken or
    typed, or the tools and their descriptions (the standing orders are in record_order's) changed. A change in a file
    it shows (prompts.sources: goals, facts, self-model, projects, corrections, surprises, commitments, drive…), whoever
    made it, comes with the next message while that session is open (_turn_context), and in a new prompt otherwise. It is written as of its own time
    (prompts.KEPT_NOW). What changes at every reply — the time, what I did since my last conversation, journal entries
    and inbox messages written while the session was quiet, unwritten conversations — comes with each message instead
    (_turn_context). None: one reply, as before."""
    reply_started = time.monotonic()
    unasked = dict(held) if held is not None else None
    voice = request.get("voice") is True
    spoken = {"voice": True} if voice else {}
    surface_state = {} if held is None else held
    view = JsonView()
    talk_id = str(request.get("talk_id") or uuid.uuid4().hex[:12])
    app = request.get("client") or "an app"
    toolbox = _answer_toolbox(cfg, state, talk_id)
    dialogue = _dialogue(request)
    with surprises.parsed_once(keep=held is not None):
        if held is not None and _session_open(cfg, held):
            _goes_on(held, dialogue[:-1])
        system = _answer_prompt(cfg, state, toolbox, request, held)
        if not dialogue or dialogue[-1]["role"] != "user":
            view.error("the conversation must end with a user message")
            return
        view.ready({"name": cfg.NAME, "model": cfg.LLM_MODEL, "journal_entries": len(state.journal_entries()),
                    "tools": len(toolbox.specs())})
        toolbox.reply_started = reply_started
        toolbox.aloud, toolbox.works_beside = voice, voice and request.get("works_beside") is True
        asked = dialogue[-1]["content"]
        said_before = _words(dialogue)
        manner = _spoken_manner(request)
        surface_note, surface = _surface_context(cfg.OPERATOR_NAME, request, surface_state)
        notes = (prompts.MANNER_NOTE.format(lines=manner) if manner else "",
                 _stopped_calls(held), prompts.TONE_REMINDER if voice and request.get("tones") is True else "", surface_note)
        message_context = "\n\n".join(filter(None, notes))
        laps = [time.monotonic()]
        told = {k: held[k] for k in ONCE if k in held} if held is not None else {}
        try:
            if held is not None:
                now = _turn_context(cfg, state, talk_id, held, _app_rules(request, held)[1], message_context,
                                    toolbox.cycles_inbox)
            else:
                now = (prompts.TURN_CONTEXT.format(operator=cfg.OPERATOR_NAME, context=message_context)
                       if message_context else "")
            laps.append(time.monotonic())
            recalled = memory.recall(state.root, asked,
                                     shown=system + "\n" + now + "\n".join(m["content"] for m in dialogue))
            laps.append(time.monotonic())
            dialogue[-1] = {**dialogue[-1], "content": images.with_attached(
                now + asked + recalled + corrections.closest(state.root, asked), state.root,
                listed_in=asked)}   # recall: not this dialogue; corrections: before every reply (#11); images: those it lists
            laps.append(time.monotonic())
        finally:
            # Recorded after the searches: the record is itself memory, and written first it made what `prepare` had
            # already ranked stale. Recorded whatever they met: the operator said it.
            state.append_episode({"kind": "talk", "talk_id": talk_id, "role": "user", "content": asked,
                                  "via": app, **spoken, **surface, **({"manner": manner} if manner else {})})
        lost = held.get("lost") if held is not None else None
        view.prepared(**{name: round(b - a, 2) for name, a, b in zip(("context_s", "recall_s", "corrections_s"),
                                                                     laps, laps[1:])},
                      **({"lost": lost} if lost else {}))
        if lost:
            held.pop("lost")
    turn = [{"role": "system", "content": system}, *_opened(held, system, toolbox, dialogue)]
    sent = turn[1:]              # the reply adds its tool calls and their results to `turn`
    log_start = len(toolbox.log)
    interjections = Interjections(cfg, state, talk_id, app, view, surface_state)
    after = (held.pop("after", None) or "") if held is not None else ""
    fresh = held is not None and held.pop("fresh", False) and cfg.LLM_MODEL.partition("/")[0] in SESSION_CHANNELS
    if held is not None:
        held["asking"] = True        # until all of this reply is kept: a stop from here on is not one before it (answer_loop)
    reply = _respond(client, cfg, toolbox, turn, view, interjections,
                     effort=getattr(cfg, "VOICE_REASONING_EFFORT", "") if voice else "",
                     **({"stopped": after} if after else {}), **({"fresh": True} if fresh else {}))
    if held is not None and (begun := [*(held.pop("stopped_calls", None) or []), *view.calls]):
        held["stopped_calls"] = begun      # kept unless this reply comes to its end: the next message says them
    never_asked = reply is None and getattr(toolbox, "reply_plan", {}).get("stopped_unasked")
    if held is not None and reply is None and not never_asked:
        where = held.get("location")
        for k in ONCE:           # what this message was the first to say may not have reached the model: said again
            held.pop(k, None)
        held.update(told)
        if where or held.get("location"):
            held["location"] = "?"   # the session may know another one, or none: the next message says how it is now
    if held is not None and never_asked:
        _as_before(held, unasked)
    elif held is not None and reply is None and _session_open(cfg, held) and _stopped(held, toolbox, interjections, sent, after, fresh):
        # The next message goes on in the same session and says how the conversation reads now (_after_stop).
        held["changed_said"] = dict.fromkeys(held.get("changed_said") or {})    # each is told again, changed back too
    elif held is not None and (reply is None or reply.tool_calls or toolbox.reply_plan.get("cut")):
        held["open"] = None      # stopped half way, at a tool call, or ended with fewer tools: not one to go on from
        held.pop("changed_said", None)
        _lost(held, "stopped" if reply is None else "tool_calls" if reply.tool_calls else "cut")
    elif held is not None and _session_open(cfg, held):
        held["thread"] = [*said_before, ("assistant", (reply.said or reply.content or "").strip())]      # _own_words
        if view.reopened and held.pop("changed_said", None):
            held["open"] = None  # the model started again from the conversation, without the changes earlier messages
            #                      told it: the prompt is written again, and its session opened, before the next one
            _lost(held, "reopened_after_changes")
    if held is not None and view.sessionless and cfg.LLM_MODEL.partition("/")[0] in SESSION_CHANNELS:
        _without_session(held)
    elif held is not None and view.reopened and not never_asked:
        _tell_again(held, told)      # the new session was sent the conversation without what earlier messages told
    if reply is not None:
        archive_read_inbox(state, toolbox.log[log_start:], toolbox.cycles_inbox)
        said = unmarked(reply.content or "") if voice else reply.content
        if voice and request.get("tones") is True:
            said = LEANT.sub(lambda m: m[1] or m[4], said)
        state.append_episode({"kind": "talk", "talk_id": talk_id, "role": "assistant", "content": said,
                              "reasoning": reply.reasoning, "tools": toolbox.log[log_start:], "usage": reply.usage,
                              "reply_plan": toolbox.reply_plan,
                              "via": app, **spoken, **toolbox.loop_guard.record()})
        if held is not None and held.get("thread"):
            held["shown"] = said      # how the app shows it: without the marks of how it was spoken (_own_words)
    background.said(state.root, talk_id, "\n".join([asked, *interjections.heard]),
                    (said or "") if reply is not None else "(stopped before I had answered)")
    if held is not None:
        held.pop("asking", None)
        if reply is not None:
            held.pop("stopped_calls", None)


def _stopped_calls(held: dict | None) -> str:
    """What the replies cut short right before this message had begun. The apps show only what reached them before the
    Stop, and a message often goes on with the one whose reply it stopped: asked again, it was done again. Calls that only read, or that were held and not run, are left out (JsonView.calls)."""
    calls = (held or {}).get("stopped_calls") or []
    if not calls:
        return ""
    lines = [f"- {call}: {how or 'no result known, it may have been done'}" for call, how in calls[-STOPPED_CALLS_TOLD:]]
    if len(calls) > STOPPED_CALLS_TOLD:
        lines.insert(0, f"- {len(calls) - STOPPED_CALLS_TOLD} earlier calls, which I can no longer name")
    return prompts.STOPPED_CALLS.format(calls="\n".join(lines))


STOPPED_CALLS_TOLD = 20


def _inbox_names(state: State) -> set[str]:
    inbox = state.root / "inbox"
    return {p.name for p in inbox.glob("*.md")} if inbox.is_dir() else set()


def _section_now(cfg, name: str, value: str) -> str:
    """A section of prompts.sources as the prompt would show it now, within the same budget."""
    text = json.loads(value)
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    if not text.strip():
        return "(empty now)"
    if name == "goals":
        return prompts.goals_text(text, cfg.GOALS_CHARS)
    budget, keep, where = prompts.SECTIONS.get(name, (None, "head", ""))
    return prompts.cut(text, budget, where, keep) if budget and keep in ("head", "tail") else text


def _turn_context(cfg, state: State, talk_id: str, held: dict, threads: str = "", message_context: str = "",
                  cycles_inbox: set[str] | None = None) -> str:
    """What a voice session's kept system prompt cannot say (answer, `held`), read again at every reply: the time; at
    the first reply what I did since my last conversation (as a one-reply prompt says it); later, the journal entries
    and inbox messages that came while the session was quiet (a cycle runs in the pauses), and the unwritten
    conversations whenever they changed; the operator's location when he shares it. Each is said once, at the reply it
    is new for. The app's digest of the other open threads (`threads`) comes with every message."""
    parts = [f"It is now {clock.now():%A %Y-%m-%d %H:%M}."]
    entries, inbox = state.journal_entries(), _inbox_names(state)
    if "journal" not in held:
        if since := since_last_talk(state, cfg.OPERATOR_NAME).strip():
            parts.append(since)
        held["journal"], held["inbox"] = held.get("seen") or (len(entries), inbox)     # prepared before it was asked
        since_when = "this conversation was prepared"
    else:
        since_when = "my last reply in this conversation"
    if new := entries[held["journal"]:]:
        parts.append(f"## Journal entries written since {since_when}\n\n" + prompts.cut(
            "\n\n".join(e.strip() for e in new), cfg.CONTEXT_JOURNAL_CHARS, "memory/journal.md", "tail"))
    if arrived := inbox - held["inbox"]:
        parts.append(f"{len(arrived)} new message(s) arrived in inbox/ since {since_when}: "
                     + ", ".join(sorted(arrived)) + ".")
    held["journal"], held["inbox"] = len(entries), inbox
    unwritten = recovery.unwritten_context(state, cfg.OPERATOR_NAME, exclude=talk_id)   # this one: the dialogue
    if unwritten and unwritten != held.get("unwritten"):
        parts.append("## Recent conversations I have not written up yet (transcripts)\n\n" + unwritten)
    held["unwritten"] = unwritten
    said = held.get("changed_said") or {}
    if changed := sorted(k for k, v in (held.get("changed") or {}).items() if v != said.get(k)):
        if _session_open(cfg, held):
            parts.append("Changed since the prompt above was written. Each section below replaces the one there.\n\n"
                         + "\n\n".join(f"## {k.replace('_', ' ').capitalize()}, as it is now\n\n"
                                       f"{_section_now(cfg, k, held['changed'][k])}" for k in changed))
        else:
            parts.append("Changed since the prompt above was written, by my cycle at work beside this conversation or by my "
                         f"own replies: {', '.join(changed).replace('_', ' ')}. Where this message depends on them, read "
                         "them again (my files, or search_memory).")
        held["changed_said"] = dict(held["changed"])
    # With every message, unlike the rest: a model asked afresh each time (no session of its own) is sent the earlier
    # messages without what was added to them, and would know of no other thread from the second one on.
    if threads:
        parts.append(threads)
    if work := background.at_work(state.root, set() if cycles_inbox is None else cycles_inbox):
        parts.append(work)
    # The operator's location, never in the kept prompt (prompts.location_line): said at the first reply, again only
    # when a new report came, and withdrawn when he stops sharing it.
    where = prompts.location_line(cfg.OPERATOR_NAME)
    key = prompts.location_key(where)
    if key and key != held.get("location"):
        parts.append(where)
    elif not key and held.get("location"):
        parts.append(prompts.LOCATION_GONE.format(operator=cfg.OPERATOR_NAME))
    held["location"] = key
    if message_context:
        parts.append(message_context)
    return prompts.TURN_CONTEXT.format(operator=cfg.OPERATOR_NAME, context="\n\n".join(parts))


# What opens a model session before the operator has spoken (_open). The answer is dropped.
OPENING = ("[SHAFT] The operator is about to speak to you in this conversation. Nothing is asked of you yet. "
           "Answer with exactly: ok")
SESSION_CHANNELS = ("codex", "claudecode", "grok", "antigravity")   # plans whose model session stays open between requests


def _open(cfg, client: Client, toolbox: Toolbox, request: dict, held: dict) -> None:
    """Have the model read the kept prompt and the conversation so far before the operator has spoken: a session that
    starts with his message gave its first word after 4.3 s at the median, one already open after 1.9 s (2026-12-19).
    Only where the session stays open (SESSION_CHANNELS) and only when the one open has another prompt. The exchange
    stays in the first request that follows (_opened), so that the channel goes on from it."""
    if cfg.LLM_MODEL.partition("/")[0] not in SESSION_CHANNELS:
        return
    key = hash((held["system"], json.dumps(_offered(toolbox), default=str)))
    if held.get("open") == key:
        return
    so_far = _dialogue(request)
    ask = {"role": "user", "content": OPENING}
    reply = client.stream([{"role": "system", "content": held["system"]}, *so_far, ask], 1024, purpose=SESSION_OPENING, fresh=True,
                          tools=_offered(toolbox),
                          **({"reasoning_effort": effort} if (effort := cfg.VOICE_REASONING_EFFORT) else {}))
    if reply.tool_calls:          # it did something else: the next request starts a session of its own, as before
        _lost(held, "opening_tool_calls")
        return
    for name in ("thread", "stopped"):
        held.pop(name, None)
    held.update(open=key, opening=([ask, {"role": "assistant", "content": reply.content}], _words(so_far)))
    _tell_again(held)             # it read the conversation alone, without what earlier messages told


def _dialogue(request: dict) -> list[dict]:
    return [{"role": m["role"], "content": _text(m.get("content"))}
            for m in request.get("messages", []) if m.get("role") in ("user", "assistant")]


def _words(dialogue: list[dict]) -> list[tuple[str, str]]:
    return [(m["role"], m["content"].strip()) for m in dialogue]


def _history_lost(held: dict, reason: str, old: list[tuple[str, str]], new: list[tuple[str, str]]) -> None:
    """Where the conversation the session knows (`old`) and the one asked about (`new`) stop agreeing: no words of it."""
    at = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    (old_role, old_text), (new_role, new_text) = ((side[at] if at < len(side) else ("none", "")) for side in (old, new))
    _lost(held, reason, same_first=at, old_items=len(old), new_items=len(new), old_role=old_role, new_role=new_role,
          old_len=len(old_text), new_len=len(new_text), only_spaces=old_role == new_role
          and "".join(old_text.split()) == "".join(new_text.split()))


def _goes_on(held: dict, dialogue: list[dict]) -> None:
    """Forget the open model session when this conversation cannot go on in it (something before my last answer reads
    otherwise, or was said since it was opened): it is read all again anyway, so the prompt is written again too, and
    nothing told in that session counts as said."""
    now, opening, thread = _words(dialogue), held.get("opening"), held.get("thread")
    if held.get("stopped"):
        if _after_stop(held, [*dialogue, {"role": "user", "content": ""}]):
            return
    elif opening and opening[1] == now:
        return
    elif thread and (now == thread or _own_words(thread, held.get("shown"), [*dialogue, {"role": "user", "content": ""}])[:-1] != dialogue):
        return
    held["open"] = None
    for name in ("prepared", "changed_said", "stopped"):
        held.pop(name, None)
    if opening:
        _history_lost(held, "opening_differs", opening[1], now)
    elif thread:
        _history_lost(held, "thread_differs", thread, now)
    else:
        _lost(held, "no_thread")


def _own_words(thread: list[tuple[str, str]], as_shown: str | None, dialogue: list[dict]) -> list[dict]:
    """The conversation with my last answer as the model session gave it, when the app now shows it otherwise (cut
    where the operator interrupted it, with a reaction under it) or shows something after it (a typed message and its
    answer): the session goes on only from its own words (planchannel), so the new message says how it reads now.
    An answer shown only without its marks (`as_shown`) reads the same: told that it now reads without them, I would
    stop using them. Unchanged when anything before that answer differs: then the model reads it all again."""
    now, before = _words(dialogue[:-1]), len(thread) - 1
    if (as_shown and now[:before] == thread[:before] and len(now) > before and now[before][0] == "assistant"
            and "".join(now[before][1].split()) == "".join(as_shown.split())):   # spaces: llm.respace mends some
        now[before] = thread[before]
        dialogue = [*dialogue[:before], {"role": "assistant", "content": thread[before][1]}, *dialogue[before + 1:]]
    if now == thread or len(now) <= before or now[:before] != thread[:before]:
        return dialogue
    shown = now[before + 1:] if now[before] == thread[before] else now[before:]
    return [*dialogue[:before], {"role": "assistant", "content": thread[before][1]},
            {**dialogue[-1], "content": _noted(_reads_now(shown), dialogue[-1]["content"])}]


def _reads_now(shown: list[tuple[str, str]]) -> str:
    says = "\n\n".join(f"[{'me' if role == 'assistant' else 'operator'}]\n{text}" for role, text in shown)
    return ("[SHAFT, how this conversation reads now, from my last answer on: it replaces what I remember of it]\n\n"
            f"{says}\n\n[SHAFT, end of that: the new message follows]\n\n")


def _noted(note: str, content):
    """A message's content with `note` before it: a text, or its parts when it comes with images (images.with_attached)."""
    return note + content if isinstance(content, str) else [{"type": "text", "text": note}, *content]


# What a message says once (_turn_context), by its name in `held`.
ONCE = ("journal", "inbox", "unwritten", "location")


def _tell_again(held: dict, told: dict | None = None) -> None:
    """What messages said once since the prompt was written is said again by the next one: the model that reads it has
    not seen them. `told`: what those before the last message had told, when only they are missing. Not what I did
    since my last conversation: its titles are in the journal, and asked twice to mention them, I would."""
    seen = held.get("seen")
    if seen and "journal" in held and (told is None or told.get("journal", seen[0]) > seen[0]
                                       or told.get("inbox", set()) - seen[1]):
        held["journal"], held["inbox"] = seen
    for name in ("unwritten", "location"):
        if told is None or told.get(name) and told[name] == held.get(name):
            held.pop(name, None)


def _without_session(held: dict) -> None:
    """The plan failed and another model answered, from the conversation alone: it has none of what earlier messages
    told, and a session the plan opens later will not have it either. The next reply writes the prompt again and tells
    everything again. Counted as said, it was missing from every later answer."""
    for name in ("at", "open", "opening", "thread", "stopped", "changed", "changed_said", "mind_told"):
        held.pop(name, None)
    _tell_again(held)
    _lost(held, "no_session")


def _as_before(held: dict, before: dict | None) -> None:
    """A reply stopped before the model was asked anything changed nothing: neither what the open session has read nor
    what was told in it. Keep diagnostics and whether the client has sent a screen."""
    lost = held.get("lost")
    surface = held.get("surface")
    held.clear()
    held.update(before or {})
    held.pop("lost", None)
    held.pop("prepared", None)       # used: what the prompt shows is checked again
    if lost:
        held["lost"] = lost
    if surface:
        held["surface"] = True


def _mark(content) -> str:
    """The name of a message for the supervisor, made of its text as planchannel.asked_mark(_text) makes it."""
    text = content if isinstance(content, str) else "".join(p["text"] for p in content if p.get("type") == "text")
    return hashlib.sha256(text.encode()).hexdigest()


def _stopped(held: dict, toolbox: Toolbox, interjections: Interjections, sent: list[dict],
             earlier: str = "", fresh: bool = False) -> bool:
    """A reply stopped while the model was answering, no tool running: the open model session has read the message and the
    results of any tool that ran, and what it was writing was not heard, or only its beginning. Keep what the session knew before it (`sent`: the request, without the
    prompt), so the next message can go on there. The operator often goes on speaking a second after his message is sent:
    read all again, the conversation cost that message 2 s (2026-12-27). False: not such a stop."""
    opening = held.pop("opened_with", None)
    before = sent[:-3] if opening else sent[:-1]
    if (not getattr(toolbox, "reply_plan", {}).get("stopped_asking") or interjections.heard
            or not opening and (not before or before[-1]["role"] != "assistant")):
        return False
    held["thread"] = _words(before)
    # Those stopped before it in a row too: this one may have been stopped on its way to the supervisor.
    held["stopped"] = {"mark": " ".join([*earlier.split(), _mark(sent[-1]["content"])]), "opening": opening,
                       "fresh": fresh}        # said again: it may not have come to the supervisor
    return True


def _after_stop(held: dict, dialogue: list[dict]) -> list[dict] | None:
    """The conversation for the session that heard a message whose reply was stopped: what it knew before, then the new
    message, which says how the conversation reads since. None: it cannot go on from there."""
    thread, opening = held.get("thread") or [], held["stopped"]["opening"]
    if not opening:
        noted = _own_words(thread, held.get("shown"), dialogue)
        return noted if len(noted) == len(thread) + 1 and noted[-1] is not dialogue[-1] else None
    now, n = _words(dialogue[:-1]), len(thread)
    if now[:n] != thread or len(now) == n:
        return None
    return [*dialogue[:n], *opening, {**dialogue[-1], "content": _noted(_reads_now(now[n:]), dialogue[-1]["content"])}]


def _opened(held: dict | None, system: str, toolbox: Toolbox, dialogue: list[dict]) -> list[dict]:
    """The conversation as the open model session knows it: with the exchange that opened it, right before the message
    that follows, once. Not when something was said since that the session has not read (a typed message, an answer
    worded otherwise): then the reply starts a session that has it all. After this reply the session holds the reply
    itself, and goes on from that."""
    if held is None:
        return dialogue
    key = hash((system, json.dumps(_offered(toolbox), default=str)))
    held.pop("after", None)
    held.pop("opened_with", None)
    if held.get("stopped"):
        noted = _after_stop(held, dialogue) if held.get("open") == key else None
        stopped = held.pop("stopped")
        if noted:
            held["after"], held["opened_with"], held["fresh"] = stopped["mark"], stopped["opening"], stopped["fresh"]
            return noted             # `thread` and `shown` stay: this reply may be stopped too
        held.pop("thread", None)
    opening, so_far = held.pop("opening", None) or (None, None)
    thread, shown = held.pop("thread", None), held.get("shown")
    opened_key = held.get("open")
    if opened_key != key or so_far != (now := _words(dialogue[:-1])):
        if opening and opened_key is not None:  # an earlier reset already recorded its reason
            if opened_key != key:
                _lost(held, "opening_key")
            else:
                _history_lost(held, "opening_differs", so_far, now)
        opening = None
        if held.get("open") == key and thread:
            dialogue = _own_words(thread, shown, dialogue)
    held["fresh"] = not (opening or opened_key == key and thread and _words(dialogue[:-1]) == thread)
    held["open"], held["opened_with"] = key, opening
    return [*dialogue[:-1], *opening, dialogue[-1]] if opening else dialogue


def prepare(cfg, state: State, request: dict, held: dict, client: Client | None = None) -> dict:
    """Do now what the next reply would do before its first model call, and say nothing: at Talk's opening, and
    again while the operator is still speaking (`text`: what was heard so far). The kept prompt is written again only
    when something in it changed, the conversations not written up are read, and memory is searched for the words
    heard, so the reply finds them ranked (memory._rankings); only for voice, before speech starts, the model session is
    opened too (_open). It consumes nothing that is said once (_turn_context).
    Returns the new `held`: one that failed or was stopped half way leaves the old one as it was."""
    held.setdefault("lost", [])  # A failed warm-up leaves its diagnostics for the reply.
    ready = {k: v for k, v in held.items() if k != "prepared"}
    talk_id = str(request.get("talk_id") or "")
    toolbox = _answer_toolbox(cfg, state, talk_id)
    if request.get("changed") is True and not ready.get("thread") and not ready.get("stopped"):
        ready["open"] = None      # the open model session still holds the unheard answer
        _lost(ready, "changed")
    if (so_far := _dialogue(request)) and _session_open(cfg, ready):
        _goes_on(ready, so_far)   # an answer cut where he interrupted it is told with the next message (_own_words)
    with surprises.parsed_once(keep=True):
        _answer_prompt(cfg, state, toolbox, request, ready)
        recovery.unwritten_context(state, cfg.OPERATOR_NAME, exclude=talk_id)
        text = str(request.get("text") or "").strip()
        memory.search(state.root, text or "conversation")
        if text:
            corrections.closest(state.root, text)
    ready["prepared"] = (ready["asked"], time.monotonic())
    if request.get("voice") is True and not text and client is not None:
        try:
            _open(cfg, client, toolbox, request, ready)
        except KeyboardInterrupt:     # the operator's message came first: the rest is ready for it
            _lost(ready, "opening_stopped")
        except Exception as e:        # the reply opens it, as before
            _lost(ready, "opening_error")
            print(f"voice warm-up: model session not opened ({type(e).__name__}: {e})", file=sys.stderr)
    return ready


PREPARES_TYPED = "prepares_typed"   # read in this file by the supervisor: `prepare` makes no model call for a typed reply
REQUEST_TAKEN = "request_taken"   # answer_loop: the request is read, and a Stop from here on is its own
REQUEST_DONE = "request_done"   # answer_loop: one request's reply is over (answered, interrupted or failed)


def answer_loop(cfg, state: State, client: Client, inp=None, held: dict | None = None) -> None:
    """The replies of one session of the supervisor's API (`answer --loop`): one process for the
    whole conversation, so its model session, its memory index and its broker stay up between replies. Each stdin
    line prepares the next reply (`prepare`) or answers as `answer` does, then emits `request_done`.
    EOF or {"type": "end"} ends it. The supervisor holds the instance during each request. A cycle may run in a
    pause, so the next reply checks for changes (State reads files, caches check revisions and _turn_context runs).
    SIGINT stops the request in progress. A late SIGINT while waiting for the next request is ignored, so a numbered
    request is acknowledged (`request_taken`) and the supervisor holds its Stop until then. A failed
    warm-up leaves the process usable. An unhandled reply error ends it so the next reply starts a new process."""
    inp = inp or sys.stdin
    held = {} if held is None else held
    view = JsonView()
    while True:
        try:
            line = inp.readline()
        except KeyboardInterrupt:           # a Stop that came after its reply ended
            continue
        if not line:
            break
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict):
            continue
        if request.get("type") == "end":
            break
        warming = request.get("type") == "warm"
        before = dict(held)
        try:
            if request.get("request") is not None:
                view._emit(type=REQUEST_TAKEN, request=request["request"])
            if not warming:
                if "deadline" in request:
                    os.environ["SHAFT_DEADLINE"] = request["deadline"]
                answer(cfg, state, client, request, held)
            else:
                held = prepare(cfg, state, request, held, client)
        except KeyboardInterrupt:           # stopped outside a model call (_respond handles those)
            view.interrupted()
            if not warming and held.pop("asking", None):     # answered, and stopped while that was being kept
                held["open"] = None
                for name in ("changed_said", "thread", "stopped", "opening"):
                    held.pop(name, None)
                where = held.get("location")
                _tell_again(held)
                if where:
                    held["location"] = "?"
                _lost(held, "stopped")
            elif not warming:
                _as_before(held, before)
        except Exception as e:
            view.error(f"{type(e).__name__}: {e}")
            if not warming:
                view._emit(type=REQUEST_DONE)
                raise
            print(f"voice warm-up: {type(e).__name__}: {e}", file=sys.stderr)
        view._emit(type=REQUEST_DONE)


QUEUE_SPEC = _spec("queue_for_next_cycle", "Queue conversation work for a live cycle of mine; sends no reply. While we "
                   "talk aloud it can start at once, beside the conversation.",
                   {"task": {"type": "string"}, "why": {"type": "string"}})
PLAN_SPEC = _spec("plan_reply", "Set this reply's budget, counted from its start, within the configured ceilings.",
                  {"calls": {"type": "integer", "minimum": 1}, "seconds": {"type": "integer", "minimum": 1},
                   "why": {"type": "string"}})


def _offered(toolbox: Toolbox) -> list[dict]:
    """The tools a reply's model calls offer."""
    return toolbox.specs() + [QUEUE_SPEC, PLAN_SPEC, background.SPEC]


def no_answer(ended_by: str) -> str:
    """What the operator is told when a reply stops before it has answered: supervisor/api.py's no_answer, word for word."""
    if ended_by == "repeating":
        return ("I stopped before I could answer: I kept making the same request and got nowhere. "
                "Ask me again, or tell me what to do differently.")
    return "I stopped before I could answer: I ran out of steps. Ask me to go on."


def _respond(client: Client, cfg, toolbox: Toolbox, messages: list[dict], view, interjections=None, effort: str = "",
             stopped: str = "", fresh: bool = False):
    """Stream one reply, reporting each phase to the view:
    waiting for the model → reading my memory (prompt %) → thinking → answer / tools.
    `effort`: this reply's reasoning effort for every model call, in place of the client's (a spoken reply's
    VOICE_REASONING_EFFORT); "" keeps LLM_REASONING_EFFORT. `stopped`, `fresh`: Client.stream's, for the first model
    call."""
    began = getattr(toolbox, "reply_started", time.monotonic())
    first_logged = len(toolbox.log)
    when = getattr(toolbox, "conversation_when", clock.now())
    plan = toolbox.reply_plan = {
        "calls": getattr(cfg, "TALK_REPLY_CALLS", 6), "seconds": getattr(cfg, "TALK_REPLY_S", 90),
        "why": "", "planned": False, "refused": 0, "used_calls": 0, "used_s": 0, "queued": False,
    }

    def plan_reply(args: dict) -> str:
        calls, seconds, why = args.get("calls"), args.get("seconds"), args.get("why")
        if (type(calls) is not int or calls <= 0 or type(seconds) is not int or seconds <= 0
                or not isinstance(why, str) or not why.strip()):
            plan["refused"] += 1
            return "ERROR: calls and seconds must be positive integers and why must be non-empty text"
        for knob, value, default in (("TALK_REPLY_MAX_CALLS", calls, 20), ("TALK_REPLY_MAX_S", seconds, 300)):
            ceiling = getattr(cfg, knob, default)
            if ceiling > 0 and value > ceiling:
                plan["refused"] += 1
                return (f"ERROR: {knob} ceiling is {ceiling}; answer now with what you can, "
                        "and queue_for_next_cycle the rest.")
        plan.update(calls=calls, seconds=seconds, why=why.strip(), planned=True)
        view.status("planned", f"up to {calls} calls / {seconds} s: {why.strip()}")
        return f"Reply budget set to {calls} calls / {seconds} s, counted from the start of this reply."

    def used_calls() -> int:
        # agent.run logs controls too; only toolbox calls spend the reply's calls budget.
        return sum(e["tool"] not in controls for e in toolbox.log[first_logged:])

    def queue(args: dict) -> str:
        task, why = args.get("task"), args.get("why")
        if not all(isinstance(s, str) and s.strip() for s in (task, why)):
            return "ERROR: task and why must be non-empty text"
        stamp = clock.now()
        inbox = toolbox.root / "inbox"
        # The conversation it came from: the cycle answers there, after what was said since (the supervisor's
        # send_message conversation=, refused until read_thread has read it). A talk with a named speaker has none.
        conv = toolbox.commit_talk_id
        try:
            path = inbox / f"{stamp:%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:8]}-from-self.md"
            _atomic_write(
                path, f"From: {cfg.NAME}\nTo: {cfg.NAME}\nKind: queued from conversation\n"
                + (f"Conversation: {conv} — answer in it: send_message(conversation={conv})\n" if conv else "")
                + ("Asked: aloud\n" if getattr(toolbox, "aloud", False) else "")
                + f"Date: {when:%Y-%m-%d %H:%M}\n\n{task.strip()}\n\nWhy: {why.strip()}\n"
                + (("Handle this as soon as you read it" if getattr(toolbox, "aloud", False) else
                    "Handle this in your next live cycle") + " and answer the operator in that conversation: "
                   "read it first with read_thread (it may have moved on since), then send_message with "
                   f"conversation={conv}, written as its next turn as it stands now — rephrase, shorten, "
                   "or send nothing if it was settled there.\n"
                   + ("He asked for it aloud. If he is still talking with me there, he hears this message read out: begin "
                      "with the result in one or two spoken sentences, and keep tables, code and long detail for a "
                      "document.\n" if getattr(toolbox, "aloud", False) else "") if conv else
                   "Handle this in your next live cycle and report back to the operator.\n")
                + "\n" + QUEUED_RULE + "\n")
        except OSError as e:
            return f"ERROR: could not queue task: {e}"
        plan["queued"] = True
        if getattr(toolbox, "aloud", False):
            # He is talking with me and goes on: the work starts now, not at my next timed wake (#686).
            if background.hand_over(toolbox.root, conv, path.name):
                return (f"Queued in inbox/{path.name}. My cycle at work now takes it at its next step, before the rest of its "
                        "own work; if it is about to end, the next one starts with it. The answer comes in this "
                        "conversation, aloud if we are still talking.")
            if getattr(toolbox, "works_beside", False):
                return (f"Queued in inbox/{path.name}. A cycle starts on it as soon as this reply is over, while we go on "
                        "talking. The answer comes in this conversation, aloud if we are still talking.")
        return (f"Queued in inbox/{path.name} for my next cycle"
                + ("; its answer will come back in this conversation." if conv else "."))

    # Told once the same call kept coming back: the reply ended there, and the operator got no answer (2026-12-30).
    answer_now = ("You kept making the same call, so no more tools run in this reply. Answer now in words: what you "
                  "found, what you did, and what is not done. Do not promise work that nothing has queued.")

    controls = {"queue_for_next_cycle": agent.Control(QUEUE_SPEC, queue),
                "plan_reply": agent.Control(PLAN_SPEC, plan_reply, repeatable=True),
                "background_work": agent.Control(background.SPEC, lambda args: background.control(
                    toolbox.root, toolbox.commit_talk_id, args), repeatable=True)}
    asking: list[bool] = []      # one per model call: whether it is still answering
    tools = _offered(toolbox)
    toolbox.loop_guard = loopguard.Guard(cfg.LOOP_GUARD, cfg.LOOP_EFFECT_ROUNDS)

    def on_progress(processed: int, total: int) -> None:
        if total:
            view.status("reading my memory", f"{processed * 100 // total}% of {total / 1000:.1f}k tokens")

    def on_tool_text(name: str, chars: int) -> None:   # the model is still writing this tool call
        view.status(f"writing a call to {name}" if name != "?" else "writing a tool call",
                    f"{chars / 1000:.1f}k chars" if chars >= 1000 else f"{chars} chars")

    def call(msgs, t=tools):
        calls, seconds = plan["calls"], plan["seconds"]
        if not t:                      # agent.run's last turn of a reply that kept repeating a call: words only
            plan.update(cut=True, repeating=True)     # with fewer tools: this model session is not gone on from
        elif (calls > 0 and used_calls() >= calls
                or seconds > 0 and time.monotonic() - began >= seconds):
            t = [controls["queue_for_next_cycle"].spec]   # the rest waits for a cycle
            plan["cut"] = True
            msgs = [*msgs, {"role": "user", "content": "[runtime] Reply now, saying what you will do next. "
                           "The reply-first budget is used: no more tools, except queue_for_next_cycle for "
                           "the work you have not done."}]
        started, first = time.monotonic(), []
        asking.append(True)

        def timed(f):   # notes when the first generated text arrives: before it, the prompt is being read
            def g(*a):
                if not first:
                    first.append(time.monotonic())
                return f(*a)
            return g

        reply = client.stream(msgs, cfg.MAX_TOKENS_TALK, purpose="talk", tools=t,
                              on_content=timed(view.content_chunk), on_reasoning=timed(view.reasoning_chunk),
                              on_retry=view.retry, on_progress=on_progress, on_tool_text=timed(on_tool_text),
                              **({"reasoning_effort": effort} if effort else {}),
                              **({"stopped": stopped} if stopped and len(asking) == 1 else {}),
                              **({"fresh": True} if fresh and len(asking) == 1 else {}))
        asking[-1] = False
        ended, u = time.monotonic(), reply.usage or {}
        out = u.get("completion_tokens") or 0
        gen_s = ended - first[0] if first else 0.0
        view.usage(prompt_tokens=u.get("prompt_tokens") or 0, completion_tokens=out,
                   cached_tokens=(u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                   seconds=round(ended - started, 2), first_token_s=round(first[0] - started, 2) if first else None,
                   tokens_per_s=round(out / gen_s, 1) if gen_s > 0.5 and out else None, cost=u.get("cost"),
                   session=u.get("shaft_session"),      # a plan's model session: "kept", or why it was opened again
                   **({"session_why": u["shaft_session_why"]} if u.get("shaft_session_why") else {}),
                   **({"session_unheard": True} if u.get("shaft_session_unheard") else {}))
        return reply

    # What each call writes in notes/docs/ and notes/artifacts/: the reply's cards are what its own calls wrote, never
    # what another thread or the operator wrote while it ran (writes.py).
    watch = writes.Watch(toolbox.root) if hasattr(view, "writes_tracked") else None

    def on_tool_start(name: str, args: str) -> None:
        view.tool_start(name, args)
        if watch:
            watch.start(name)

    def on_tool(name: str, args: str, result: str) -> None:
        if watch:
            view.tool_end(name, args, not result.startswith("ERROR"), result, wrote=watch.end())
        else:
            view.tool_end(name, args, not result.startswith("ERROR"), result)
        view.status("waiting for the model")

    seen = [dict(d) for d in (toolbox.docs_seen, toolbox.read_at, toolbox.just_read, toolbox.told, toolbox.parts)]
    if watch:
        view.writes_tracked()
    view.status("waiting for the model")
    try:
        outcome = agent.run(client, messages, toolbox, max_tokens=cfg.MAX_TOKENS_TALK, purpose="talk",
                            max_steps=cfg.MAX_STEPS_TALK, controls=controls, call=call, on_tool=on_tool,
                            on_tool_start=on_tool_start, interjections=interjections,
                            answer_on_repeat=answer_now,
                            keep_turns=getattr(cfg, "RESULTS_KEEP_TURNS", 0))
        view.turn_end(outcome.steps, outcome.ended_by)
        if outcome.ended_by != "answer" and outcome.reply is not None:
            # The words beside its last calls were shown as said on the way. The record, and a cycle of mine beside this
            # conversation, held them as my answer; they hold what the operator was told.
            plan["unanswered"] = {"ended_by": outcome.ended_by, "words": outcome.reply.content or ""}
            return replace(outcome.reply, content=no_answer(outcome.ended_by))
        return outcome.reply
    except KeyboardInterrupt:
        plan["stopped_asking"] = asking[-1:] == [True]      # the model was answering: no tool was running (_stopped)
        plan["stopped_unasked"] = not asking                # it was not asked anything yet (_as_before)
        view.interrupted()
    except LLMError as e:
        view.error(str(e))
    finally:
        plan.update(used_calls=used_calls(), used_s=round(time.monotonic() - began, 2))
    # This turn is dropped from the conversation, and what it read with it.
    toolbox.docs_seen, toolbox.read_at, toolbox.just_read, toolbox.told, toolbox.parts = seen
    return None

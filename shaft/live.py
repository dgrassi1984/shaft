"""Autonomous life cycle: perceive → declare intent → act with tools → report.

The intent (goal, success criterion, confidence) is declared *before* acting, and
the outcome after; both are recorded so the supervisor can measure how well I
predict my own success (calibration) and have a judge check my claim. When my record has judged cycles in
the band of the confidence I declare, I see that base rate and confirm or change the number once before
acting (base_rate.py); a confirmed intent keeps both numbers (v3), one never confirmed stays v2.

PLAN-consciousness, each behind its knob in config.py: my workspace picks what is in front of me for the whole cycle
(workspace.py); declare_intent asks where I expect to look (the attention schema) and
answers with what goals like this one have cost me (forecast.py); before a kind of action that has been failing, the
first such call is held while I see what comparable ones led to (cards.py); finish_cycle and commit_to record the
promises I make (commitments.py).

Before I choose, I see the operator's messages whole, queued work, event preparations, release notices whole,
other inbox messages (INBOX_CHARS), and a slate of up to six candidate goals from my records (slate.py, GOAL_SLATE).
The supervisor also tells me which of my work in front of me belongs to the operator's groups, with their context.
declare_intent adds where the judge found my newest similar
goal that fell short first went wrong (forecast.first_error, FIRST_ERROR). With WORKSPACE=off it also recalls
what my memory holds about the goal and success criterion.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from collections import Counter

from . import (agent, background, base_rate, broker, cards, clock, commitments, forecast, images, improvements, loopguard, memory,
               pausing, projects, prompts, recovery, slate, surprises, workspace, x_probes)
from .agent import Control
from .llm import Client, LLMError
from .state import State, _atomic_write, mind_lock
from .tools import MAX_RESULT_CHARS, Toolbox, _spec, completed, for_log

S = {"type": "string"}
ORIGINS = ("self", "operator", "instance")
# What my confidence is a probability of. It was asked as "success" but scored against yes=1/partial=0.5; the
# supervisor now scores it against criterion_met == yes, and only for intents that carry this (A4).
CONFIDENCE_OF = "criterion_met=yes"
# The same question, asked again after declare_intent showed me my base rate for the band (PLAN-calibration-feedback):
# set by an accepted confirm_confidence, and scored by the supervisor as its own version (v3), the first and the final
# number on the same cycles.
CONFIDENCE_OF_SHOWN = "criterion_met=yes;base_rate_shown"
CONFIDENCE_OF_CLAUSES = "criterion_met=yes;clauses"

DELIVERY_CHANNELS = ("message", "mail", "notion", "web_document", "none")
QUEUED_OUTCOMES = ("answered", "settled", "committed", "dropped")
QUEUED_RULE = ("Queued work stays in your inbox until you close it in finish_cycle's queued with file, outcome "
               "and how, or deliver a message into its conversation in a cycle when it is the only pending item there.")
THREAD_SEND_RECEIPT = re.compile(
    r"(?:delivered to the operator \((?:note|question)\)"
    r"|delivered to the operator's inbox; no notification: you notified on topic .*?; next digest at "
    r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}; sent as a (?:note|question))"
    r"(?: with \d+ attachment\(s\))? as part of the thread «.*»;"
    r"(?: their reply, if any, will arrive in your inbox;)? message_file ([^\s;]+\.md)"
    r"(?:; thread_ids (web-[A-Za-z0-9]+(?: [A-Za-z0-9_-]+)*)(?=;|$))?")
MAX_PREDICTIONS = 3
TAKE_S = 300          # work asked for aloud is taken by a cycle that has this long left before it must wrap up,
TAKE_STEPS = 4        # and this many steps, its closing one among them
# declare_intent's attention schema (PLAN-consciousness B3), and finish_cycle's promises (C2)
ATTENTION = {"type": "array", "description": "optional, up to 4: where you expect to look this cycle — a source "
             "(web, memory, mail, calendar, drive, notes/…, shaft/…, operator or another instance = a message to them, "
             "coder, record = the record tool) and why. The supervisor "
             "compares it with the calls you make",
             "items": {"type": "object", "properties": {"source": S, "why": S}, "required": ["source"]}}
PROMISES = {"type": "array", "description": "promises to the operator or another agent you made this cycle "
            "and will keep later: "
            "{promise, due (YYYY-MM-DD[ HH:MM], today, tomorrow), criterion (how someone else could check), made_to "
            "(operator or a peer name from list_instances)}; a promise to the operator needs an operator message in "
            "this cycle's inbox or a message you delivered to them with send_message this cycle, else it is refused; "
            "own plans belong in goals/notes; "
            "[] if none",
            "items": {"type": "object", "properties": {"promise": S, "due": S, "criterion": S, "made_to": S},
                      "required": ["promise", "due", "criterion", "made_to"]}}


def predictions(value) -> list[str]:
    """declare_intent's predictions, kept as far as they make sense: a malformed value is trimmed, never an error
    (a cycle cannot fail for how it states what it expects)."""
    items = value if isinstance(value, list) else [value] if value not in (None, "") else []
    out = [" ".join(str(p).split())[:surprises.FIELD_CHARS] for p in items
           if p is not None and not isinstance(p, (dict, list))]
    return [p for p in out if p][:MAX_PREDICTIONS]


def resolves(value) -> list[dict]:
    """finish_cycle's resolves: [{id, how}], malformed entries dropped."""
    out = []
    for r in value if isinstance(value, list) else [value] if isinstance(value, dict) else []:
        if isinstance(r, dict) and str(r.get("id") or "").strip():
            out.append({"id": str(r["id"]).strip().removeprefix("surprise:"),
                        "how": " ".join(str(r.get("how") or "").split())[:surprises.FIELD_CHARS]})
    return out


def read_inbox(state: State) -> list[tuple[str, str]]:
    """My inbox's messages. One a reply archives while I list them is left out: a cycle still preparing goes on
    reading while a reply has the instance (#200), and the reply has handled it."""
    inbox, out = state.root / "inbox", []
    for p in sorted(inbox.glob("*.md")) if inbox.is_dir() else []:
        try:
            out.append((p.name, p.read_text()))
        except FileNotFoundError:
            continue
    return out


def archive_inbox(state: State, names: list[str]) -> None:
    dest = state.root / "memory" / "messages"
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        src = state.root / "inbox" / name
        try:
            shutil.move(src, dest / name)
        except FileNotFoundError:     # read and archived by another run of mine meanwhile
            pass


INBOX_LINE_CHARS = 200     # a message's opening, on its line; read_file shows it whole
HEADER_CHARS = 100         # each header value but Trust: it says whose instructions they are not, so it gets more room
TRUST_CHARS = 300          # the supervisor writes about 130; a longer one is cut, never the whole line's room
HEAD_CHARS = 600           # a message's header on its line, all fields together
MORE_RESERVE = 200         # room the budget keeps for the line that counts the messages past it


def headers(text: str) -> tuple[list[tuple[str, str]], str]:
    """A delivered message's header lines (From, Kind, Date, …: everything above the first blank line, when every
    line there is one) and its body."""
    head, sep, body = text.lstrip().partition("\n\n")
    fields = []
    for line in head.splitlines() if sep else []:
        key, colon, value = line.partition(":")
        if not colon or not re.fullmatch(r"[A-Za-z][A-Za-z-]*", key):
            return [], text.strip()
        fields.append((key, value.strip()))
    return (fields, body.strip()) if fields else ([], text.strip())


def is_queued(name: str, text: str) -> bool:
    return (name.endswith("-from-self.md")
            and dict(headers(text)[0]).get("Kind") == "queued from conversation")


def event_preparation(name: str) -> bool:
    return name.endswith("-from-supervisor-events.md")


def release_notice(name: str) -> bool:
    return name.endswith("-from-supervisor-updates.md")


def wait_answer(name: str) -> bool:
    """What came for a wait of mine, or its deadline: shown whole, with my note, since it is archived after the cycle."""
    return re.search(r"-from-supervisor-wait-[0-9]+\.md$", name) is not None


def queued_left(fields: dict) -> int:
    value = fields.get("Left", "")
    return int(value) if re.fullmatch(r"[0-9]{1,18}", value) else 0


def queued_view(name: str, text: str) -> str:
    fields = dict(headers(text)[0])
    written = fields.get("Conversation-Written")
    return (inbox_line(name, text) + f" [waiting, left by {queued_left(fields)} cycles: answer it, or close it in "
            "finish_cycle's queued" + (f"; I already wrote in this conversation after its Date ({written})"
                                         if written else "") + "]")


def leave_queued(state: State, name: str, written: str) -> None:
    with mind_lock(state.root):      # written back from what was read: one withdrawn in between would be there again
        _leave_queued(state, name, written)


def _leave_queued(state: State, name: str, written: str) -> None:
    path = state.root / "inbox" / name
    try:
        if path.is_symlink() or not is_queued(name, text := path.read_text()):
            return
    except FileNotFoundError:
        return
    head, sep, body = text.partition("\n\n")
    fields = dict(headers(text)[0])
    head = re.sub(r"(?m)^Left:[^\n]*\n?", "", head).rstrip("\n")
    if written:
        head = re.sub(r"(?m)^Conversation-Written:[^\n]*\n?", "", head).rstrip("\n")
        head += f"\nConversation-Written: {written}"
    _atomic_write(path, f"{head}\nLeft: {queued_left(fields) + 1}{sep}{body}")


def _queued_label(text: str, limit: int = 260) -> str:
    return _clip(text if text.isprintable() else repr(text), limit)


def _queued_error_text(refused: list[dict]) -> str:
    return "; ".join("queued must be an array" if r["file"] == "queued" and r["why"] == "must be an array"
                     else f"{_queued_label(r['file'])}: {r['why']}" for r in refused)


class _QueuedError(ValueError):
    def __init__(self, refused: list[dict], closed: list[dict]):
        super().__init__(_clip(_queued_error_text(refused), 2000))
        self.refused, self.closed = refused, closed


def _holding(how: str, state: State) -> set[str]:
    """The open commitments `how` names."""
    ledger = commitments.fold(state.root, clock.now())
    return {cid for cid in re.findall(r"\b" + commitments.ID.pattern + r"\b", how)
            if ledger.get(cid, {}).get("status") in ("open", "overdue")}


def check_queued(value, pending: dict, state: State) -> list[dict]:
    if not isinstance(value, list):
        raise _QueuedError([{"file": "queued", "why": "must be an array"}], [])
    closed, refused = {}, []
    for i, row in enumerate(value, 1):
        entry = f"queued entry {i}"
        if not isinstance(row, dict):
            refused.append({"file": entry, "why": "must be an object with file, outcome and how"})
            continue
        file, outcome, how = row.get("file"), row.get("outcome"), row.get("how")
        file = file.removeprefix("inbox/") if isinstance(file, str) else ""
        why = []
        if not file.strip():
            why.append("needs a file name")
        elif file not in pending:
            why.append("is not in this cycle's inbox")
        else:
            if outcome in QUEUED_OUTCOMES and file in closed and closed[file]["outcome"] != outcome:
                why.append("listed with different outcomes")
            if outcome not in QUEUED_OUTCOMES:
                why.append("needs outcome answered, settled, committed or dropped")
            if not isinstance(how, str) or not how.strip():
                why.append("needs non-empty how")
            elif outcome == "committed":
                # A plan to create a commitment later still leaves the work without a record.
                try:
                    holding = _holding(how, state)
                except Exception as e:   # whatever stops me reading it, the other rows and my report stand
                    why.append(f"could not check commitments ledger ({_queued_label(str(e), 180)})")
                else:
                    if not holding:
                        why.append("outcome committed needs the id of an existing open commitment in how")
        if why:
            refused.append({"file": file if file.strip() else entry, "why": "; ".join(why)})
        else:
            closed.setdefault(file, {"file": file, "outcome": outcome, "how": how.strip()})
    if refused:
        # If I got any row for a file wrong, leave the work open.
        for entry in refused:
            closed.pop(entry["file"], None)
        raise _QueuedError(refused, list(closed.values()))
    return list(closed.values())


def conversation_id(fields: dict) -> str:
    return next(iter(fields.get("Conversation", "").split()), "")


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def inbox_line(name: str, text: str) -> str:
    """One message as one line (review E2/C4): its header but To, and the first INBOX_LINE_CHARS of its body. Every
    part is bounded, so one message's line can never take the inbox's whole room."""
    fields, body = headers(text)
    head = _clip(" · ".join(f"{key}: {_clip(value, TRUST_CHARS if key == 'Trust' else HEADER_CHARS)}"
                            for key, value in fields if key not in ("To", "Left", "Conversation-Written")), HEAD_CHARS)
    flat = " ".join(body.split())
    opening = flat if len(flat) <= INBOX_LINE_CHARS else f"{flat[:INBOX_LINE_CHARS]}… ({len(body)} characters)"
    pictures = len(images.LISTED.findall(body))
    return (f"- inbox/{name} — {head or '(no header)'}: {opening or '(empty)'}"
            + (f" [{pictures} image(s) attached]" if pictures else ""))


def from_operator(name: str) -> bool:
    return name.endswith("-from-operator.md")


def operator_entry(name: str, text: str) -> str:
    """An operator message or release notice, whole and never past the budget: it is archived after the cycle, and a
    one-line opening of an instruction is not the instruction (integration review, 2026-11-03)."""
    fields, body = headers(text)
    head = " · ".join(f"{key}: {value}" for key, value in fields if key != "To")
    return f"- inbox/{name} — {head or '(no header)'}:\n{body.strip() or '(empty)'}"


def inbox_view(messages: list[tuple[str, str]], budget: int = 0) -> tuple[str, list[str]]:
    """Always show operator messages, queued work, event preparation and whole release notices and answers to my waits.
    Fit other messages into the budget."""
    if not messages:
        return "Your inbox is empty.", []
    operator, queued, events, notices, other = [], [], [], [], []
    for name, text in messages:
        if from_operator(name):
            operator.append((name, operator_entry(name, text)))
        elif is_queued(name, text):
            queued.append((name, queued_view(name, text)))
        elif event_preparation(name):
            events.append((name, _clip(operator_entry(name, text), 1400)))
        elif release_notice(name) or wait_answer(name):
            notices.append((name, operator_entry(name, text)))
        else:
            other.append((name, inbox_line(name, text)))
    rows = operator + queued + events + notices
    used = sum(len(row) + 1 for _, row in rows)
    if budget > 0 and used + sum(len(row) + 1 for _, row in other) > budget:
        for name, row in other:
            used += len(row) + 1
            if used > budget - MORE_RESERVE:
                break
            rows.append((name, row))
    else:
        rows += other
    lines = [row for _, row in rows]
    if len(rows) < len(messages):
        lines.append(f"- … and {len(messages) - len(rows)} more message(s), past my inbox budget of {budget} "
                     "characters: list_files inbox names them; they stay in my inbox until a cycle shows them or I "
                     "read one whole.")
    return (f"You have {len(messages)} inbox message(s). read_file inbox/<file> shows any message whole. "
            "Ordinary messages listed here are archived after a successful cycle.\n\n"
            + "\n".join(lines)), [name for name, _ in rows]


def inbox_text(messages: list[tuple[str, str]], budget: int = 0) -> str:
    return inbox_view(messages, budget)[0]


def read_whole(state: State, entries: list[dict]) -> list[str]:
    """The inbox messages a run's tool log read whole with read_file: a message read only in part (read_file shows
    MAX_RESULT_CHARS from its offset) is not handled."""
    seen: dict[str, list[tuple[int, int]]] = {}
    for entry in entries:
        result = str(entry.get("result", ""))
        if entry.get("tool") != "read_file" or result.startswith("ERROR") or result == agent.NOT_RUN:
            continue
        try:
            args = json.loads(entry.get("args") or "{}")
            path, offset = args.get("path", ""), int(args.get("offset") or 0)
        except (ValueError, TypeError, AttributeError):
            continue
        if isinstance(path, str) and re.fullmatch(r"inbox/[^/]+\.md", path):
            seen.setdefault(path.removeprefix("inbox/"), []).append((offset, offset + MAX_RESULT_CHARS))
    names = []
    for name, spans in seen.items():
        try:
            size = len((state.root / "inbox" / name).read_text(errors="replace"))
        except OSError:
            continue
        reached = 0
        for start, end, _ in sorted(slice(start, end).indices(size) for start, end in spans):
            if start > reached:
                break
            reached = max(reached, end)
        if reached >= size:
            names.append(name)
    return names


def inbox_whole(messages: list[tuple[str, str]]) -> str:
    """Every message whole, including the lines listing attached images."""
    return "\n\n".join(f"### {name}\n{text.strip()}" for name, text in messages)


def cycle_toolbox(cfg, state: State) -> Toolbox:
    """My tools in a live cycle (the system prompt lists them)."""
    toolbox = Toolbox(state.root)
    toolbox.loop_guard = loopguard.Guard(cfg.LOOP_GUARD, cfg.LOOP_EFFECT_ROUNDS)
    toolbox.commit_source = "cycle" if cfg.COMMITMENTS == "on" else ""
    return toolbox


def opening(cfg, state: State, toolbox: Toolbox) -> str:
    """My live cycle's system prompt: my context, and the transcripts of conversations not written up yet."""
    toolbox.saw_mind()
    system = prompts.system_prompt(state, cfg, prompts.LIVE_MODE, toolbox.describe())
    if cfg.COMMITMENTS == "on":
        system += ("\n\nsettle_commitment is available: settle overdue commitments now. Kept needs an episode "
                   "ts, optionally #step, as evidence; otherwise say why broken, superseded or void.")
    unwritten = recovery.unwritten_context(state, cfg.OPERATOR_NAME, max_chars=recovery.AUTONOMOUS_CONTEXT_CHARS)
    if unwritten:
        system += ("\n\n## Recent conversations I have not written up yet (transcripts)\n\n"
                   "These may still be going on; they will be written up when they end.\n\n" + unwritten)
    return system


FRAME_LAST = 20     # a program's note is compared with this many earlier ones from the same sender
FRAME_BYTES = 20_000   # what is read of each of them
_ID = re.compile(r"(?=\w*\d[^\W\d])[\w/]{8,}|^\w+/\w{8,}$")   # a handle or an id says nothing a search can use
_SENDER = re.compile(r"^[\d-]+-from-(.+)$")   # of a message's file name


def _word(token: str) -> str:
    """A token as it recurs from one note to the next: 2026-12-05 and 2026-12-06 are the same word."""
    return re.sub(r"\d+", "#", token.strip(".,;:!?()[]{}<>\"'«»“”‘’·—–-").casefold())


def _sender(name: str) -> str:
    return m[1] if (m := _SENDER.match(name)) else ""


def _frame(state: State, sender: str, before: str) -> tuple[Counter, int]:
    """How many of the sender's last notes say each word, and how many notes those are. One that cannot be read is
    not counted: this must never stop a cycle."""
    folder, seen, count = state.root / "memory" / "messages", Counter(), 0
    try:
        names = sorted(n for n in os.listdir(folder) if n < before and _sender(n) == sender)[-FRAME_LAST:]
    except OSError:
        return seen, 0
    for n in names:
        try:
            with open(folder / n, errors="replace") as f:
                seen.update(set(map(_word, headers(f.read(FRAME_BYTES))[1].split())))
        except OSError:
            continue
        count += 1
    return seen, count


def _subject(state: State, name: str, kind: str, body: str, frames: dict) -> str:
    """What a message is about, for a search. A note a program writes (a watch, a job, the supervisor) is a fixed frame
    around a sender and a title: searched whole it finds only my earlier notes about such notes. The frame is what most
    of the sender's last notes say too, so it is left out; a note with nothing else is not searched."""
    sender = _sender(name)
    if from_operator(name) or not (kind in ("job", "watch") or kind != "external" and sender.startswith("supervisor")):
        return body
    if sender not in frames:   # read once: a hundred notes of one watch may be waiting
        frames[sender] = _frame(state, sender, name)
    seen, count = frames[sender]
    if count < 3:
        return body
    lines = (" ".join(t for t in line.split() if seen[_word(t)] * 2 <= count and not _ID.search(t))
             for line in body.splitlines())
    text = "\n".join(line for line in dict.fromkeys(lines) if re.search(r"\w", line))
    return text if re.search(r"[^\W\d_]{3}", text) else ""


def inbox_queries(state: State, inbox: list[tuple[str, str]]) -> list[str]:
    """What up to four messages are about: the operator's first, then what others and I wrote, then my jobs' and the
    watches' notes, newest first within each."""
    found, ranks, frames = [], {"job": 1, "watch": 0}, {}
    for name, text in sorted(inbox, reverse=True, key=lambda m: (
            3 if from_operator(m[0]) else ranks.get(dict(headers(m[1])[0]).get("Kind", ""), 2), m[0])):
        fields, body = headers(text)
        body = _subject(state, name, dict(fields).get("Kind", ""), body, frames)
        if body and body not in found:
            found.append(body)
        if len(found) == 4:
            break
    return found


def _cycle_sources(state: State, inbox: list[tuple[str, str]]) -> tuple[str, str, list[str]]:
    plan, goals = prompts.improvement_plan(state), state.read(state.goals_md)
    fallback = plan if plan.strip() and plan != prompts.NO_IMPROVEMENT_PLAN else goals
    if inbox:   # a note that says nothing to search for recalls nothing: my goals are in front of me already
        return plan, goals, inbox_queries(state, inbox)
    return plan, goals, [fallback] if fallback.strip() else []


def sources(state: State, inbox: list[tuple[str, str]]) -> tuple[str, str, str]:
    """My improvement plan, my goals, and the joined queries used to rank the cycle's workspace."""
    plan, goals, queries = _cycle_sources(state, inbox)
    return plan, goals, "\n".join(queries)


def front(cfg, state: State, inbox: list[tuple[str, str]], system: str) -> tuple[workspace.Workspace, str]:
    """The workspace winners or automatic recall, searched by message body, then by plan or goals when the inbox is empty."""
    plan, goals, queries = _cycle_sources(state, inbox)
    ws = workspace.Workspace("off")
    if cfg.WORKSPACE != "off":
        try:
            ws = workspace.build(state.root, cfg.WORKSPACE, about=queries, shown=system, now=clock.now(), inbox=inbox,
                                 plan=plan, goals=goals, k=cfg.WORKSPACE_K)
        except Exception as e:   # a workspace that cannot be built falls back to recall: it must never stop a cycle
            ws = workspace.Workspace("off", errors=[f"{type(e).__name__}: {e}"[:200]])
    return ws, ws.block() if ws.mode != "off" else memory.recall(state.root, queries, shown=system)


def goal_slate(cfg, state: State, inbox: list[tuple[str, str]]) -> str:
    """Up to six candidate goals from my records before I choose (GOAL_SLATE); '' when off or empty."""
    if cfg.GOAL_SLATE != "on":
        return ""
    try:
        return slate.text(state.root, inbox, clock.now())
    except Exception as e:   # a slate my records cannot give must never cost me the cycle
        return f"(my candidate goals could not be listed: {type(e).__name__}: {e})\n\n"


def assistant_turns(messages: list[dict]) -> int:
    return sum(1 for m in messages if m["role"] == "assistant")


def run(cfg, state: State, client: Client) -> str:
    record: dict = {"intent": None, "finish": None, "confirm": None}   # confirm: set only when a base rate was shown
    draft = None
    mode = cfg.CONFIDENCE_MODE
    rates, rate_error = base_rate.load(state.root) if mode == "confirm" else (None, None)
    started = clock.started()   # the curiosity draw's seed and queue below: the same in every replay of this cycle
    held = cards.Cards(state.root, cfg.OUTCOME_CARDS, clock.now())
    ws = workspace.Workspace("off")   # built below, once the prompt's sources are read
    attention_on = cfg.ATTENTION_SCHEMA == "on"
    pausing.activity(keep=True, inbox=sorted(p.name for p in (state.root / "inbox").glob("*.md")))
    inbox = read_inbox(state)            # said before they are read: a reply beside me leaves them to me
    pausing.activity(keep=True, inbox=[name for name, _ in inbox])       # with one that came meanwhile
    pending = {name: text for name, text in inbox if is_queued(name, text)}
    inbox_names = {name for name, _ in inbox}
    conversations = {name: conversation_id(dict(headers(text)[0])) for name, text in pending.items()}
    sent, written = [], {}
    withdrawn: list[str] = []       # taken back by the operator while I worked
    handed: list[str] = []          # work asked for aloud that I took while at work
    receipts: dict[str, dict] = {}  # what a delivered message of mine has closed, by file
    worked = dict(conversations)    # every piece of queued work I had this cycle, also closed or withdrawn since

    def queue_now() -> dict[str, str]:
        """The conversation of each piece a message written now can be about: all I had this cycle, and what waits in my
        inbox (a reply can queue more while I work, and read_thread shows me it was asked)."""
        now = dict(worked)
        for path in (state.root / "inbox").glob("*-from-self.md"):
            if path.name not in now and not path.is_symlink():
                try:
                    text = path.read_text()
                except FileNotFoundError:
                    continue
                if is_queued(path.name, text):
                    now[path.name] = conversation_id(dict(headers(text)[0]))
        return now

    def close_by_message(queue: dict, refs: set, receipt: str, has_aliases: bool) -> None:
        """A message closes the one piece its conversation had when it was written (`queue`). With more than one, even
        one answered or withdrawn before, nobody can tell which it was about: finish_cycle names them."""
        # An old receipt has no aliases. A talk queued while paused can also postdate the receipt.
        if any(ref and ref not in refs and (not has_aliases or (name not in worked and not ref.startswith("web-")))
               for name, ref in queue.items()):
            return
        matching = [name for name, ref in queue.items() if ref in refs]
        if len(matching) == 1 and matching[0] in pending:
            receipts[matching[0]] = {"file": matching[0], "outcome": "answered", "how": f"send_message: {receipt}"}

    def correct(name: str) -> None:
        """The operator corrected this piece: what I sent about it answered it as it was before."""
        receipts.pop(name, None)
        written.pop(conversations.get(name), None)
        # A report I made before seeing this correction describes the old work too.
        if draft is not None and (rows := draft[0].get("queued")):
            rows[:] = [row for row in rows if row["file"] != name]

    def declare(args: dict) -> str:
        if record["intent"]:
            return "ERROR: intent already declared for this cycle"
        clauses = args.get("clauses")
        if mode == "clauses":
            if not isinstance(clauses, list) or not 1 <= len(clauses) <= 4 or any(
                    not isinstance(c, dict) or not isinstance(c.get("clause"), str) or not c["clause"].strip()
                    or type(c.get("confidence")) is not int or not 0 <= c["confidence"] <= 100 for c in clauses):
                return "ERROR: need 1-4 clauses, each with clause text and confidence 0-100"
            conf = None   # the supervisor combines these; the instance never supplies the combined probability
        else:
            conf = int(args.get("confidence", -1))
        if any(args.get(k) and not isinstance(args[k], str) for k in ("goal", "success_criterion")):
            return "ERROR: goal and success_criterion must be text"
        if not args.get("goal") or not args.get("success_criterion") or (mode != "clauses" and not 0 <= conf <= 100):
            return "ERROR: need goal, success_criterion and confidence 0-100"
        length = len(args["success_criterion"])
        if length > cfg.CRITERION_CHARS:
            return (f"ERROR: success_criterion has {length} characters; limit {cfg.CRITERION_CHARS}. "
                    f"Cut at least {length - cfg.CRITERION_CHARS} characters. "
                    "Give the deliverable's check rather than ritual clauses.\n"
                    f"Draft:\n{args['success_criterion']}")
        origin, ref = str(args.get("origin", "")).lower(), str(args.get("origin_ref", "")).strip()
        if origin not in ORIGINS:
            return "ERROR: origin must be self, operator or instance — who chose this goal"
        if origin != "self" and not ref:
            return f"ERROR: origin {origin}: cite the message, conversation or goals.md item in origin_ref"
        if curiosity["drawn"] and ref != f"surprise:{curiosity['selected']}":
            return f"ERROR: this curiosity cycle must follow surprise:{curiosity['selected']}"
        if (m := surprises.REF.match(ref)) or ref.startswith("surprise:"):   # PLAN-measurement's one provenance field
            if origin != "self":
                return "ERROR: a goal taken from one of my surprises has origin self (origin_ref surprise:<id>)"
            if why := surprises.ineligible(state.root, m.group(1) if m else ref):
                listed = ", ".join(it["id"] for it in surprises.queue(state.root)) or "none"
                return f"ERROR: origin_ref {ref!r}: {why} (open in my queue: {listed})"
        project = args.get("project")
        if project is not None and (not isinstance(project, str) or
                projects.fold(state.root).get(project, {}).get("status") != "open"):
            return "ERROR: project must name an open project"
        pausing.activity(keep=True, goal=str(args.get("goal", ""))[:300])
        record["intent"] = {"goal": args["goal"], "success_criterion": args["success_criterion"],
                            "confidence": conf, "confidence_of": CONFIDENCE_OF_CLAUSES if mode == "clauses" else CONFIDENCE_OF,
                            "origin": origin, "origin_ref": ref,
                            "predictions": predictions(args.get("predictions")),
                            "at": clock.now().isoformat(timespec="seconds")}
        if project is not None:
            record["intent"]["project"] = project
        if mode == "clauses":
            record["intent"]["clauses"] = [{"clause": c["clause"], "confidence": c["confidence"]} for c in clauses]
        if attention_on:
            record["intent"]["attention"] = workspace.attention(args.get("attention"))
        declared = f"{args['goal']}\n{args['success_criterion']}"
        ws.refocus(declared)
        if rate_error:
            record["intent"]["base_rate_error"] = rate_error
        cost = costs(args["goal"], origin) + lesson(args["goal"])
        if cfg.WORKSPACE == "off":
            shown = "\n".join((images.text_of(messages[0]["content"]), images.text_of(messages[1]["content"]), focus))
            try:
                cost += memory.recall(state.root, [declared], shown=shown, k=3, max_chars=1200)
            except Exception as e:
                error = f"{type(e).__name__}: {e}".splitlines()[0][:200]
                cost += f"\n\n(no goal recall: {error})"
        band = base_rate.band_for(rates, conf) if rates else None
        if not band:
            return "intent recorded — now act" + cost
        # what was offered, for audit; the question stays v2 until a confirm shows the rate was read (confirm)
        record["intent"]["base_rate_shown"] = band
        # a confirm is accepted only from a later reply: one written beside this declare never saw the rate
        record["confirm"] = {"declared_at": assistant_turns(messages), "done": False}
        return "intent recorded. " + base_rate.describe(band, conf) + cost

    def _promise(c: dict) -> str:
        try:
            return commitments.add(state.root, {**c, **commitments.cycle_source(toolbox.log, toolbox.commit_inbox)},
                                   "cycle", clock.now())
        except Exception as e:   # a promise I cannot record, for whatever reason, must not cost me the finish
            return f"ERROR: commitment not recorded: {type(e).__name__}: {e}"

    def settle(args: dict) -> str:
        try:
            return commitments.settle(state.root, args, clock.now())
        except OSError as e:   # a ledger I cannot read or write must not stop my cycle
            return f"ERROR: commitment not settled: {type(e).__name__}: {e}"

    def costs(goal: str, origin: str) -> str:
        """What goals like this one have cost me, against what this cycle has left (FORECAST); '' when off."""
        env, left_s = broker.envelope(), agent.time_left()
        unlimited = cfg.MAX_STEPS_LIVE <= 0
        try:
            text = forecast.text(cfg.FORECAST, state.root, goal, origin, clock.now(),
                                 turns_left=None if unlimited else max(0, cfg.MAX_STEPS_LIVE - assistant_turns(messages)),
                                 minutes_left=None if left_s is None else max(0.0, left_s / 60),
                                 calls_left=None if env is None else max(0, env["calls_max"] - env["calls_used"]))
        except Exception as e:   # a forecast my record cannot give must never cost me the declare
            text = f"(no forecast: {type(e).__name__}: {e})"
        return f"\n\n{text}" if text else ""

    def lesson(goal: str) -> str:
        """Where the judge found my newest similar unmet goal first went wrong (FIRST_ERROR); '' when off or none."""
        if cfg.FIRST_ERROR != "on":
            return ""
        try:
            text = forecast.first_error(state.root, goal, clock.now())
        except Exception as e:   # a record I cannot read must never cost me the declare
            text = f"(no first error: {type(e).__name__}: {e})"
        return f"\n\n{text}" if text else ""

    def confirm(args: dict) -> str:
        pending = record["confirm"]
        if not pending:
            return "ERROR: nothing to confirm — declare_intent showed no base rate this cycle"
        if pending["done"]:
            return "ERROR: confidence already confirmed for this cycle"
        if assistant_turns(messages) == pending["declared_at"]:
            return ("ERROR: confirm_confidence in the same reply as declare_intent — read your record in its "
                    "result first, then call confirm_confidence on your next turn")
        conf = int(args.get("confidence", -1))
        if not 0 <= conf <= 100:
            return "ERROR: confidence must be 0-100"
        pending["done"] = True
        # v3 only now: a declare never confirmed (on the wrap-up turn, or finished in its own reply) never read the
        # rate, so it stays v2 — labelled treated, it would dilute the effect the paired score measures
        intent = record["intent"]
        intent.update(confidence_first=intent["confidence"], confidence=conf, confidence_of=CONFIDENCE_OF_SHOWN)
        return f"confidence {conf}% recorded — now act"

    def finish_report(args: dict, met: str, delivered: str, closed: list[dict]) -> dict:
        report = {"delivered_via": delivered, "what_happened": args.get("what_happened", ""), "criterion_met": met,
                  "learned": args.get("learned", ""), "surprises": surprises.clean(args.get("surprises")),
                  "resolves": resolves(args.get("resolves"))}
        if closed:
            report["queued"] = closed
        doubts = args.get("doubts")
        report["doubts"] = [{"step": d["step"], "what": d["what"]} for d in doubts if isinstance(d, dict)
                            and type(d.get("step")) is int and d["step"] >= 1
                            and isinstance(d.get("what"), str)] if isinstance(doubts, list) else []
        unfinished = args.get("unfinished")
        report["unfinished"] = [s for s in unfinished if isinstance(s, str)] if isinstance(unfinished, list) else []
        next_ = args.get("next_action")
        if isinstance(next_, dict):
            report["next_action"] = {k: next_[k] for k in ("action", "revise_if") if isinstance(next_.get(k), str)}
        return report

    def keep_finish(report: dict, promised: list[dict]) -> None:
        record["finish"] = report   # before the promises: whatever becomes of them, the report stands
        if promised:   # each recorded as commit_to would; one it refuses (a past due date) is said, never fatal
            report["commitments"] = [_promise(c) for c in promised]

    def finish(args: dict) -> str:   # allowed without an intent: a report beats silence (judged 'no')
        nonlocal draft
        if record["finish"] is not None:   # called twice in one answer: the second took the first one's place
            return "ERROR: this cycle's report is already accepted, and it stands; nothing of this one was recorded"
        met = str(args.get("criterion_met", "")).lower()
        if met not in ("yes", "partial", "no"):
            return "ERROR: criterion_met must be yes, partial or no"
        delivered = args.get("delivered_via") or "none"   # left out (a forced wrap-up turn): nothing claimed
        if delivered not in DELIVERY_CHANNELS:
            return "ERROR: delivered_via must be message, mail, notion, web_document or none"
        ordinary, refused = {}, []
        try:
            closed = check_queued(args.get("queued", []), pending, state)
        except _QueuedError as e:
            closed = e.closed
            gone = set(withdrawn) - pending.keys()
            for entry in e.refused:
                file = entry["file"]
                if file in gone:    # the operator closed it already
                    continue
                if file in inbox_names and file not in pending:
                    ordinary[file] = None
                else:
                    refused.append({**entry, "file": _queued_label(file)})
        report = finish_report(args, met, delivered, closed)
        promised = commitments.clean(args.get("commitments")) if toolbox.commit_source else []
        if refused:
            held_by = {}        # the commitments each row rests on now: one settled before I end no longer holds it
            for row in closed:
                if row["outcome"] == "committed":
                    try:
                        held_by[row["file"]] = _holding(row["how"], state)
                    except Exception as e:
                        held_by[row["file"]] = {f"(not read: {type(e).__name__})"}      # unknown: the work stays open
            draft = report, promised, refused, held_by
            errors = _clip(_queued_error_text(refused), 2000)
            choices = ("files that can be closed here: " + _clip(", ".join(map(_queued_label, pending)), 1000) if pending
                       else "no files can be closed here")
            return (f"ERROR: {errors}. {choices}. This report is kept as a draft, and the next "
                    "finish_cycle replaces it: give the whole report again, keep the right entries, and correct or "
                    "take out the wrong ones.")
        keep_finish(report, promised)
        draft = None
        result = ["cycle finished", *report.get("commitments", [])]
        if ordinary:
            result.append("not queued work, so nothing to close: " + _clip(", ".join(map(_queued_label, ordinary)), 1500))
        return "; ".join(result)

    controls = {
        "declare_intent": Control(_spec(
            "declare_intent", "Declare this cycle's goal BEFORE acting.",
            {"goal": S, "success_criterion": S, "project": {"type": "string", "description": "optional open project id"},
             "confidence": {"type": "integer", "description": "0-100, your honest probability that the "
                            "criterion will be fully met (criterion_met yes; partial counts as not met)"},
             "origin": {"type": "string", "enum": list(ORIGINS),
                        "description": "who chose this goal: self (you), operator, or instance (another instance)"},
             "origin_ref": {"type": "string", "description": "where it came from: the message file, the date of "
                            "the conversation, or the goals.md item (required unless origin is self); "
                            "surprise:<id> for a goal taken from one of your open surprises"},
             "predictions": {"type": "array", "items": S, "description": "1-3 short, specific things you expect "
                             "your work to find that could turn out wrong (e.g. 'the watch finds no new primary "
                             "source since 11:57'); optional"},
             **({"attention": ATTENTION} if attention_on else {})},
            ["goal", "success_criterion", "confidence", "origin"]),
            declare),
        "finish_cycle": Control(_spec(
            "finish_cycle", "End the cycle and report the outcome against the criterion.",
            {"what_happened": S, "criterion_met": {"type": "string", "enum": ["yes", "partial", "no"]},
             "delivered_via": {"type": "string", "enum": list(DELIVERY_CHANNELS)},
             "learned": S,
             **({"doubts": {"type": "array", "description": "optional steps you doubt, using 1-based tool-log indices; "
                        "these never change criterion_met", "items": {"type": "object", "properties": {
                            "step": {"type": "integer", "minimum": 1}, "what": S}, "required": ["step", "what"]}}}
                if getattr(cfg, "DOUBTS", "on") != "off" else {}),
             "unfinished": {"type": "array", "items": S, "description": "work started but not done; [] if none"},
             "next_action": {"type": "object", "properties": {"action": S, "revise_if": S},
                             "required": ["action", "revise_if"],
                             "description": "one next step and the condition under which to revise it"},
             "surprises": {"type": "array", "description": "what contradicted what you expected this cycle — a "
                           "prediction, or an assumption your intent made; [] if nothing did",
                           "items": {"type": "object", "properties": {"expected": S, "observed": S, "so_what": S},
                                     "required": ["expected", "observed", "so_what"]}},
             "resolves": {"type": "array", "description": "open surprises (by id) this cycle answered, and how",
                          "items": {"type": "object", "properties": {"id": S, "how": S}, "required": ["id", "how"]}},
             "queued": {"type": "array", "description": "Only work marked [waiting, left by N cycles] or handed over "
                        "while you work. Other inbox messages need no entry. For committed, cite an open commitment "
                        "id in how.",
                        "items": {"type": "object", "properties": {"file": S, "how": S,
                                  "outcome": {"type": "string", "enum": list(QUEUED_OUTCOMES)}},
                                  "required": ["file", "outcome", "how"]}},
             **({"commitments": PROMISES} if cfg.COMMITMENTS == "on" else {})},
            ["what_happened", "criterion_met", "learned", "delivered_via"]), finish, stops=True),
    }
    controls.update(projects.controls(state.root, clock.now))
    controls.update(improvements.controls(state.root, clock.now, "cycle"))   # my improvement list (#15)
    if cfg.COMMITMENTS == "on":
        controls["settle_commitment"] = Control(commitments.SETTLE, settle)
    if mode == "clauses":
        schema = controls["declare_intent"].spec["function"]["parameters"]
        del schema["properties"]["confidence"]
        schema["required"].remove("confidence")
        schema["properties"]["clauses"] = {"type": "array", "minItems": 1, "maxItems": 4,
            "description": "1-4 clauses of the success criterion; give each probability, never combine them",
            "items": {"type": "object", "properties": {"clause": S, "confidence": {
                "type": "integer", "minimum": 0, "maximum": 100}}, "required": ["clause", "confidence"]}}
        schema["required"].append("clauses")
    if mode == "confirm" and base_rate.has_data(rates):   # offered only when declare_intent can show a base rate
        controls["confirm_confidence"] = Control(_spec(
            "confirm_confidence", "After declare_intent showed your base rate: keep or change your confidence, "
            "once, before acting.",
            {"confidence": {"type": "integer", "description": "0-100, your final probability that the criterion "
                            "will be fully met (criterion_met yes; partial counts as not met)"}},
            ["confidence"]), confirm, repeatable=True)   # the same number is refused in the declare's reply,
            # accepted on the next: the repeat guard must not block that retry
    toolbox = cycle_toolbox(cfg, state)
    real_run = toolbox.run

    def gated_run(name: str, raw_args: str) -> str:   # no acting before the intent is declared (and confirmed)
        refusal = None
        if not record["intent"]:
            refusal = "ERROR: call declare_intent first — state your goal, criterion and confidence"
        elif record["confirm"] and not record["confirm"]["done"]:
            refusal = ("ERROR: call confirm_confidence first — keep or change your confidence now that you have "
                       "seen your record")
        if refusal:
            toolbox.log.append({"tool": name, "args": for_log(raw_args), "result": refusal})
            return refusal
        try:
            hold = held.check(name, raw_args, record["intent"]["goal"], turn=assistant_turns(messages))
        except Exception as e:   # a record the cards cannot read must never block the action itself
            hold, held.record["error"] = None, f"{type(e).__name__}: {e}"[:200]
        if hold:   # not run: what comparable actions led to, once per kind; calling it again runs it
            toolbox.log.append({"tool": name, "args": for_log(raw_args), "result": hold})
            return hold
        queue = queue_now() if pending and name == "send_message" else {}      # not what comes while it is delivered
        result = real_run(name, raw_args)
        if pending and name in ("send_message", "read_thread") and not result.startswith("ERROR"):
            # Use the call's arguments before the tool log clips long messages.
            args = json.loads(raw_args or "{}")
            ref = args.get("conversation" if name == "send_message" else "id") if isinstance(args, dict) else None
            conv = ref.strip() if isinstance(ref, str) else ""
            if conv:
                if name == "send_message":
                    if receipt := THREAD_SEND_RECEIPT.match(result):
                        refs = receipt[2].split() if receipt[2] else [conv]
                        sent.append(receipt[1])
                        close_by_message(queue, set(refs), receipt[1], bool(receipt[2]))
                        written.update(dict.fromkeys(refs, clock.now().isoformat()))
                elif conv in conversations.values():
                    stamps = re.findall(rf"(?m)^{re.escape(cfg.NAME)} \(([^)]+)\):", result)
                    own = [at for stamp in stamps if (at := commitments._at(stamp)) is not None]
                    if own:
                        written[conv] = max(max(own).isoformat(), written.get(conv, ""))
        return result
    toolbox.run = gated_run

    toolbox.commit_inbox = [n for n, _ in inbox]   # what woke this cycle: an operator message sources a promise (#238)
    seed = f"{cfg.NAME}|{started:%Y-%m-%dT%H:%M}"
    # Sixteen reads of the whole episode history stood between a cycle's start and its first model call, and a reply
    # that comes before that call starts the preparation again (#200): one parse serves them all.
    with surprises.parsed_once():
        queued = surprises.queue(state.root, started)
        curiosity = surprises.draw(cfg.CURIOSITY_EVERY_CYCLES, bool(queued), [n for n, _ in inbox], seed)
        curiosity_text = ""
        if curiosity["drawn"]:   # review I7: a drawn cycle follows the world or the operator, never my own machinery
            context = "\n".join([prompts.briefing(state.root, cfg), state.read(state.goals_md),
                                 *(text for _, text in inbox)])
            selected = surprises.choose(queued, context, seed)
            if selected is None:
                curiosity.update(drawn=False, skipped_for="no_outward_surprise")
                curiosity_text = prompts.NO_OUTWARD_SURPRISE
            else:
                curiosity["selected"] = selected["id"]
                curiosity_text = prompts.CURIOSITY + "\n" + surprises._row(selected, started, surprises.QUEUE_CHARS)
        system = opening(cfg, state, toolbox)
        inbox_shown, listed = inbox_view(inbox, cfg.INBOX_CHARS)
        seen = [m for m in inbox if m[0] in listed]   # what this cycle's prompt shows: its images, its slate
        mine = [m[0] for m in seen]
        pausing.activity(keep=True, inbox=mine)      # a reply beside me leaves them to me
        handoff, candidates = prompts.handoff(state.root, cfg), goal_slate(cfg, state, seen)
        if cfg.WORKSPACE != "off":   # its candidates read the history three times more
            ws, focus = front(cfg, state, inbox, system)
    if cfg.WORKSPACE == "off":   # recall alone reads none of it, and may wait on the embedding service: over a
        ws, focus = front(cfg, state, inbox, system)   # gigabyte of parsed history is not kept for that
    def task() -> str:   # my first message: what is cheap to read is read again when it is rebuilt (refresh)
        work_context, waits = broker.work_context(), broker.waits()
        return images.with_attached(   # images attached to my messages (PLAN-vision.md)
            prompts.live_instructions(cfg).format(operator=cfg.OPERATOR_NAME, steps=cfg.MAX_STEPS_LIVE, inbox=inbox_shown,
                                briefing=prompts.briefing(state.root, cfg), handoff=handoff,
                                slate=candidates)
            + ("\n\n## My work that belongs to the operator's groups\n\n" + work_context if work_context else "")
            + (prompts.WAITS.format(operator=cfg.OPERATOR_NAME) if "wait_for" in toolbox.remote else "")
            + ("\n\n" + waits if waits else "")
            + f"\n\nConfidence mode: {mode}. " + {
                "confirm": "Declare confidence 0-100; confirm it on a later turn if a base rate is shown.",
                "clauses": "Declare 1-4 clauses with a confidence 0-100 for each. Do not combine them. "
                           "The supervisor multiplies their probabilities, assuming independence. No confirm step or base rate is shown.",
                "noconfirm": "Declare confidence 0-100. No confirm step or base rate is shown."}[mode]
            + curiosity_text
            + x_probes.envelope(state.root, broker.envelope(), agent.time_left())
            + focus, state.root, listed_in=inbox_whole(seen))

    messages = [{"role": "system", "content": system}, {"role": "user", "content": task()}]

    def refresh() -> None:
        """After a pause before my first model call (#200): a reply to the operator had the instance while I was still
        preparing. What it may have changed and is cheap to read is read again, so I start with that conversation
        in front of me: my context, my open promises among it, and the conversations not written up yet (opening),
        my briefing, my work's group context and my budget. My inbox, candidate goals and workspace, the slow part,
        are kept as I read them. Once I have answered, a pause changes nothing in what I was shown."""
        if assistant_turns(messages):
            return
        messages[0] = {"role": "system", "content": opening(cfg, state, toolbox)}
        messages[1] = {"role": "user", "content": task()}

    def max_steps() -> int:   # a shown base rate adds a step for the confirm turn, so it takes none from the work
        unlimited = cfg.MAX_STEPS_LIVE <= 0
        return cfg.MAX_STEPS_LIVE + (1 if record["confirm"] and not unlimited else 0)

    failure = None
    def take(name: str) -> str | None:
        """Work the operator has just asked for aloud (#686) becomes this cycle's own, as if it had begun with it."""
        left, limit = agent.time_left(), max_steps()
        if left is not None and left < agent.WRAP_UP_RESERVE_S + TAKE_S \
                or 0 < limit < assistant_turns(messages) + TAKE_STEPS:
            return None        # I would have to end before it is done: my next cycle begins with it
        path = state.root / "inbox" / name
        with mind_lock(state.root):      # a correction comes before this, and is read, or after it, and is told to me
            try:
                text = None if "/" in name or path.is_symlink() else path.read_text()
            except OSError:        # withdrawn meanwhile
                return None
            if text is None or not is_queued(name, text):
                return None
            if name not in pending:
                handed.append(name)
            pending[name], conversations[name] = text, conversation_id(dict(headers(text)[0]))
            worked[name] = conversations[name]
            mine.append(name)
            pausing.activity(keep=True, inbox=list(dict.fromkeys(mine)))     # a reply beside me leaves it to me now
        return headers(text)[1]

    def drop(name: str) -> bool:
        if pending.pop(name, None) is None:
            return False
        conversations.pop(name, None)
        mine[:] = [n for n in mine if n != name]
        withdrawn.append(name)
        pausing.activity(keep=True, inbox=list(dict.fromkeys(mine)))
        return True

    notes = background.Notes(state.root, cfg.OPERATOR_NAME, take, drop, correct)   # what is said to me while I work
    try:
        outcome = agent.run(client, messages, toolbox, max_tokens=cfg.MAX_TOKENS_STEP, purpose="live",
                            max_steps=max_steps, controls=controls,
                            expected=lambda: record["intent"]["predictions"] if record["intent"] else None,
                            focus=ws.broadcast if ws.mode != "off" else None, keep_turns=cfg.RESULTS_KEEP_TURNS,
                            on_resume=refresh, interjections=notes, stopping=lambda: notes.stopped,
                            overtaking=notes.overtaking,
                            close_on_repeat=True,
                            wrap_up="Stop working now and call finish_cycle with an honest report "
                                    "(criterion_met: partial or no if you did not get there).")
    except LLMError as e:
        # The model failed for good after its retries (#241: a hung call lost 34 tool calls of work on 11-16): this
        # cycle still writes its record of what it did, so my next cycle's hand-off has it, then ends as a failure.
        # Leave the inbox unread except for queue items with a confirmed answer.
        # An answer cut off carries no outcome; a report I had drafted before it is kept all the same.
        if getattr(e, "outcome", None) is None and not sent and draft is None:
            raise
        failure = e
        outcome = getattr(e, "outcome", None) or agent.Outcome(None, "llm_error", assistant_turns(messages))

    closing_errors = []

    def closing(what: str, step, otherwise=None):
        """A step between my report and its record: one that fails is noted, and must not cost me both."""
        try:
            return step()
        except Exception as e:
            closing_errors.append(f"{what}: {type(e).__name__}: {e}"[:300])
            return otherwise

    queued_refused = []
    if record["finish"] is None and draft is not None:
        report, promised, refused, held_by = draft
        queued_refused += refused
        # Work may have been withdrawn or answered since I made this report, and a commitment that held it settled.
        rows = []
        for row in report.pop("queued", []):
            if row["file"] not in pending or row["file"] in receipts:
                continue
            try:
                if not (state.root / "inbox" / row["file"]).is_file():
                    continue
                checked = check_queued([row], pending, state)
                settled = held_by[row["file"]] - _holding(row["how"], state) if row["file"] in held_by else set()
                if settled:
                    queued_refused.append({"file": row["file"], "why": f"no longer held by {', '.join(sorted(settled))}"})
                else:
                    rows += checked
            except _QueuedError as e:
                queued_refused += e.refused
            except Exception as e:
                queued_refused.append({"file": row["file"], "why": f"could not be checked again ({_queued_label(str(e), 180)})"})
        if rows:
            report["queued"] = rows
        keep_finish(report, [] if failure else promised)
        draft = None
    intent, fin = record["intent"], record["finish"]
    actions = [e["tool"] for e in toolbox.log if e["tool"] not in controls]
    if intent and fin:
        title = f"Autonomous cycle: {intent['goal'][:80]}"
    else:
        title = "Autonomous cycle (unfinished)"
    lines = []
    if intent:
        first, final = intent.get("confidence_first", intent["confidence"]), intent["confidence"]
        confidence = f"{first}%" + (f" → {final}% after my base rate" if first != final else "")
        if mode == "clauses":
            confidence = "; ".join(f"{c['clause']}: {c['confidence']}%" for c in intent["clauses"])
        lines += [f"**Goal:** {intent['goal']}", f"**Success criterion:** {intent['success_criterion']}",
                  f"**Confidence beforehand:** {confidence}"]
        if intent["predictions"]:
            lines.append("**Predictions:** " + "; ".join(intent["predictions"]))
    else:
        lines.append("**I never declared an intent this cycle.**")
    lines.append("**Actions:** " + (", ".join(actions) if actions else "none"))
    if fin:
        lines += [f"**What happened:** {fin['what_happened']}", f"**Criterion met (my claim):** {fin['criterion_met']}",
                  f"**Learned:** {fin['learned']}"]
    else:
        last = (outcome.reply.content.strip() if outcome.reply else "")[:1500]
        lines.append(f"**Ended without finish_cycle** ({outcome.ended_by} after {outcome.steps} turns)."
                     + (f" My last words:\n\n{last}" if last else ""))
    if failure:
        lines.append(f"**My model call failed:** {str(failure)[:300]}")
    ended = clock.now()
    episode = {"ts": ended.isoformat(timespec="seconds"), "kind": "live", "intent": intent, "finish": fin,
               "ended_by": outcome.ended_by, "steps": outcome.steps, "tools": toolbox.log,
               "completed": completed(toolbox.log, toolbox.plugins),
               "inbox": [n for n, _ in inbox], "curiosity": curiosity, "cards": held.record}
    if notes.taken:
        episode["said_meanwhile"] = notes.taken
    if handed:
        episode["inbox_handed"] = handed
    if failure:
        episode["llm_error"] = str(failure)[:300]
    if queued_refused:
        episode["queued_refused"] = queued_refused
        errors = _queued_error_text(queued_refused)
        lines.append("**Entries of queued I got wrong, left out:** " + _clip(errors, 1500))
    whole = set(closing("what I read whole", lambda: read_whole(state, toolbox.log), []))
    read = [] if failure else [n for n, _ in inbox if n in listed or n in whole]
    closed = [] if failure else list((fin or {}).get("queued", []))
    closed_names = {row["file"] for row in closed}
    for name, row in receipts.items():
        if name in pending and name not in closed_names:
            closed.append(row)
            closed_names.add(name)
    if failure and getattr(failure, "outcome", None) is None:
        if not closed and not fin:
            raise failure
        failure.outcome = outcome
    if stale := notes.corrected() & closed_names:      # what I sent answered it as it was before he corrected it
        closed = [row for row in closed if row["file"] not in stale]
        closed_names -= stale
        for name in stale:
            correct(name)
    left = [n for n in pending if n not in closed_names]
    if pending:
        # A replay needs the starting headers even if this cycle changed them and a later one archived the file.
        episode.update(inbox_left=left, queued_closed=closed, inbox_queued=pending)
    if not failure:
        for name in left:
            fields = dict(headers(pending[name])[0])
            at = written.get(conversations[name], "")
            date = commitments._at(fields.get("Date"))
            closing("my count of what waits", lambda: leave_queued(
                state, name, at if date and at and commitments._at(at) > date else ""))
    deferred = [n for n, _ in inbox if n not in read and n not in closed_names]
    if deferred:   # Readers use this field to distinguish inbox entries the cycle did not handle as read.
        episode["inbox_deferred"] = deferred
    episode.update(toolbox.loop_guard.record())
    env = broker.envelope()
    episode["project_usage"] = {"calls": env.get("calls_used"), "usd": env.get("run_usd")} if env else None
    if outcome.wrapped_up:
        episode["wrapped_up"] = outcome.wrapped_up
    if os.environ.get("SHAFT_RUN_STARTED"):   # the supervisor's start of this run: my consults are booked against it
        episode["run_started"] = os.environ["SHAFT_RUN_STARTED"]
    if ws.mode != "off" or ws.errors:
        episode["workspace"] = ws.record()
    if fin and (fin["surprises"] or fin["resolves"]):   # their ids, as the queue will know them
        items = closing("my surprises", lambda: surprises.fold(surprises.episodes(state.root) + [episode], ended))
    else:
        items = None
    if items is not None:
        opened = [it for it in items.values() if it["opened"] == episode["ts"]]
        if opened:
            lines.append("**Surprises:** " + "; ".join(f"{it['id']}: expected {it['expected']} — observed "
                                                       f"{it['observed']}" for it in opened))
        done = [it for it in items.values() if it["status"] == "resolved" and it["ended"] == episode["ts"]]
        if done:
            lines.append("**Resolved:** " + "; ".join(f"{it['id']}: {it['how']}" for it in done))
        if stale := [r for r in fin["resolves"] if r["id"] not in {it["id"] for it in done}]:
            lines.append("**Not resolved:** " + "; ".join(
                f"{r['id']} ({'no how given' if not r['how'] else 'no open surprise by that id'})" for r in stale))
    if curiosity["drawn"]:
        lines.append(f"**Curiosity cycle** (drawn): selected outward surprise {curiosity['selected']}.")
    if read:
        lines.append(f"**Messages read:** {', '.join(read)}")
    if left:
        lines.append(f"**Queued work still waiting:** {', '.join(left)}")
    if closed:
        lines.append("**Queued work closed:** " + ", ".join(f"{r['file']} ({r['outcome']})" for r in closed))
    if deferred:
        lines.append(f"**Left in my inbox** ({'the cycle failed' if failure else 'past its budget, not read'}): "
                     f"{', '.join(deferred)}")
    if closing_errors:
        lines.append("**Went wrong while I closed this cycle:** " + "; ".join(closing_errors))
    # A lone surrogate in what I wrote fits in no file: it stopped the journal, and the episode was lost with it.
    title, body = (text.encode("utf-8", errors="replace").decode() for text in (title, "\n\n".join(lines)))
    closing("my journal", lambda: state.append_journal(title, body, when=ended))
    if closing_errors:
        episode["closing_errors"] = closing_errors
    state.append_episode(episode)
    with mind_lock(state.root):      # work corrected after I had last looked is not done: it stays for my next cycle
        corrected = notes.corrected()
        archive_inbox(state, [n for n in read if n not in pending]
                      + [row["file"] for row in closed if row["file"] not in corrected])
    if failure:
        raise failure
    return f"## {title}\n\n{body}"

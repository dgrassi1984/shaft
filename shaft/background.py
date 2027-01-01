"""My cycle at work while I talk with the operator. Stdlib only.

When the operator talks with me aloud, my cycle goes on beside the conversation (the supervisor's alongside.py) in a
process of its own. The cycle reports its activity in .tmp/cycle.json for replies and the supervisor's live view. At
each step it reads what a reply left in .tmp/notes-<its pid>.jsonl: what was said meanwhile, an instruction, the
operator's stop, or work he asked for aloud (#686).

That work is a queued message in my inbox like any other (talk.py's queue), so nothing is lost if my cycle ends before it
reads the note. It is handed to the cycle at work because there is never a second one beside it, and he waited for the
first to end: 7 minutes in half of 105 cases, over 17 in one of ten (December 2026)."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

SAID_CHARS = 1500          # of the operator's words, and of my answer, that my cycle is shown
TELL_CHARS = 4000


def _file(root: Path) -> Path:
    return Path(root) / ".tmp" / "cycle.json"


def _notes(root: Path, pid: int) -> Path:
    return Path(root) / ".tmp" / f"notes-{pid}.jsonl"


def begin(root: Path) -> None:
    """The cycle's side, at its start: nothing an earlier run left counts, even one that had my pid."""
    for path in (_file(root), _notes(root, os.getpid())):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    show(root, phase="starting")


def _write_status(path: Path, fields: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}")
    data = json.dumps(fields, ensure_ascii=False)
    try:
        tmp.write_text(data)
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(data)
    os.replace(tmp, path)


def show(root: Path, **fields) -> None:
    """Merge this cycle's activity into .tmp/cycle.json. Never fails the run."""
    try:
        path, now = _file(root), {}
        try:
            now = json.loads(path.read_text())
        except (OSError, ValueError):
            pass
        if not isinstance(now, dict) or now.get("pid") != os.getpid():
            now = {"pid": os.getpid(), "started": time.time()}
        now.update(fields, ts=time.time())
        _write_status(path, now)
    except (OSError, ValueError, TypeError):
        pass


def running(root: Path) -> dict | None:
    """My cycle at work in another process now, as it last showed itself; None when there is none."""
    try:
        now = json.loads(_file(root).read_text())
        pid = int(now["pid"])
        if pid == os.getpid() or pid <= 0:
            return None
        os.kill(pid, 0)
    except PermissionError:       # alive, and not mine to signal
        return now
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return now


def beside(root: Path) -> int | None:
    """The pid of my cycle while the supervisor lets it work beside a conversation (it writes .tmp/beside), so that two
    runs of mine write my files at once. None when no cycle runs, or it is paused while I reply."""
    try:
        pid = int((Path(root) / ".tmp" / "beside").read_text())
        os.kill(pid, 0)
    except PermissionError:
        return pid
    except (OSError, ValueError):
        return None
    return pid


def overlapped(root: Path, since_ns: int) -> bool:
    """Whether two runs of mine worked at once at some time after `since_ns` (time.time_ns): the supervisor writes
    .tmp/overlap when my cycle goes beside a conversation and when it comes back. In between .tmp/beside stands, also
    once the cycle has ended and is not settled yet: what it wrote last is as new to me."""
    if (Path(root) / ".tmp" / "beside").exists():
        return True
    try:
        return int((Path(root) / ".tmp" / "overlap").read_text()) >= since_ns
    except (OSError, ValueError):
        return False


def in_hand(root: Path) -> list[str]:
    """The inbox messages my running cycle has in front of it: its own to act on and to archive."""
    names = (running(root) or {}).get("inbox")
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


BESIDE_TYPED = "beside_typed"     # the supervisor looks for this word in my code (runner.knows_beside)


def at_work(root: Path, told: set[str]) -> str:
    """For a reply of mine: what my running cycle is doing, so that I do not do it a second time. "" with none. The
    messages said to be the cycle's are added to `told`: they stay so for the whole reply, though the cycle may drop one
    for want of room, or die. Archived by the reply then, nobody had handled it."""
    now = running(root)
    if now is None:
        return ""
    goal, names = str(now.get("goal") or "").strip(), in_hand(root)
    told.update(names)
    more = f" and {len(names) - INBOX_NAMED} more" if len(names) > INBOX_NAMED else ""
    return ("My autonomous cycle is at work now. Goal: " + (goal or "not chosen yet") + "."
            + (f" Inbox messages it has in front of it: {', '.join(names[:INBOX_NAMED])}{more}." if names else "")
            + " If the operator asks about that work, or for something it is already doing, I do not do it a second time "
              "here: background_work says how it is going and gives it an instruction.")


def leave(root: Path, kind: str, talk_id: str = "", **fields) -> bool:
    """Leave the running cycle a note, read at its next step; False when no cycle is running."""
    now = running(root)
    if now is None:
        return False
    line = json.dumps({"kind": kind, "talk_id": talk_id, **fields}, ensure_ascii=False) + "\n"
    try:
        fd = os.open(_notes(root, int(now["pid"])), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8", errors="replace"))
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def said(root: Path, talk_id: str, asked: str, answered: str) -> None:
    """A reply of mine is over: my running cycle learns of it, so it follows what the operator said last."""
    if beside(root) is not None:
        leave(root, "said", talk_id, asked=asked[-SAID_CHARS:], answered=answered[:SAID_CHARS])


def hand_over(root: Path, talk_id: str, name: str) -> bool:
    """Offer the cycle at work the message inbox/<name>, work the operator has just asked for aloud; it takes it at its
    next step (Notes). False when no cycle is at work."""
    return leave(root, "asked", talk_id, file=name)


class Notes:
    """The cycle's side of the notes: each call returns the new ones as one message for its next step. `take(file)`: the
    cycle makes a queued message its own and returns its text, or None (gone, or no time left for it: then it waits in the
    inbox for the next cycle). `drop(file)`: it is no longer its own; False when it never was. `correct(file)`: the operator changed it."""

    def __init__(self, root: Path, operator: str, take=lambda file: None, drop=lambda file: False,
                 correct=lambda file: None):
        self.path, self.operator = _notes(root, os.getpid()), operator
        self.take, self.drop, self.correct = take, drop, correct
        self.asked: list[str] = []         # work asked for aloud that this cycle took, and nobody withdrew
        self.read = 0
        self.taken: list[dict] = []        # for the cycle's episode
        self.stopped = False

    def _new(self) -> tuple[list[dict], int]:
        """(the notes not read yet, where they end)"""
        try:
            data = self.path.read_bytes()
        except OSError:
            return [], self.read
        new, notes = data[self.read:data.rfind(b"\n") + 1], []       # a line still being written waits for the next step
        for line in new.decode("utf-8", errors="replace").split("\n"):
            try:
                note = json.loads(line)
            except ValueError:
                continue
            if isinstance(note, dict):
                notes.append(note)
        return notes, self.read + len(new)

    def overtaking(self) -> bool:
        """Something not read yet says that what I am about to do may not be wanted any more."""
        return any(n.get("kind") in ("stop", "withdrawn") or n.get("kind") == "tell" and n.get("file") for n in self._new()[0])

    def corrected(self) -> set[str]:
        """The queued work corrected since I last read my notes."""
        return {str(n["file"]) for n in self._new()[0] if n.get("kind") == "tell" and n.get("file")}

    def __call__(self) -> list[dict]:
        new, self.read = self._new()
        parts, talked = [], False
        for note in new:
            self.taken.append(note)
            where = f" (conversation {note['talk_id']})" if note.get("talk_id") else ""
            if note.get("kind") == "stop":
                self.stopped = True
                parts.append(f"{self.operator} asked me to stop this work{where}: {note.get('text', '')}\nEnd now with "
                             "finish_cycle, saying what is done and what is not. If this work came from a queued message, "
                             "close it there (outcome dropped), or my next cycle starts it again.")
            elif note.get("kind") == "asked":
                file = str(note.get("file") or "")
                if self.stopped or file in self.asked or (text := self.take(file)) is None:
                    continue
                self.asked.append(file)
                parts.append(f"{self.operator} has just asked for this aloud{where} and may still be talking with me. It is "
                             f"inbox/{file}, mine to do in this cycle:\n\n{text}\n\nDo it now, before I go on with my own "
                             "goal. As soon as it is done, answer in that conversation as it says, not at the end of the "
                             "cycle, and list it in finish_cycle's queued when I end. Then go on with my own goal, which "
                             "stays as I declared it. If I have declared none yet, this can be it.")
            elif note.get("kind") == "withdrawn":
                file = str(note.get("file") or "")
                if self.drop(file):
                    self.asked = [f for f in self.asked if f != file]
                    parts.append(f"{self.operator} withdrew the work in inbox/{file}{where}: {note.get('text', '')}\nLeave it "
                                 "now, and send nothing about it. It is closed already. Go on with the rest of this cycle.")
            elif note.get("kind") == "tell" and note.get("file"):
                file = str(note["file"])
                self.correct(file)
                parts.append(f"{self.operator} corrected the work in inbox/{file}{where}: {note.get('text', '')}\nIt is to do "
                             "as corrected, and that answer is still to send: one I sent before this was about the work as it "
                             "was. The correction is in the file too.")
            elif note.get("kind") == "tell":
                talked = True
                parts.append(f"While talking with {self.operator}{where} I left myself this instruction for the work I "
                             f"am doing: {note.get('text', '')}")
            else:
                talked = True
                parts.append(f"{self.operator} and I talked while I worked{where}.\n{self.operator}: "
                             f"{note.get('asked', '')}\nMy answer: {note.get('answered', '')}")
        if not parts:
            return []
        return [{"role": "user", "content": "[SHAFT, while you work]\n\n" + "\n\n".join(parts)
                 + ("" if self.stopped or not talked else "\n\nThese were answered there: do not answer them again. If they change "
                    "what this work should be, follow the newest instruction; otherwise go on with it. Files may have "
                    "changed since you read them."
                    + (f" That did not answer the work I was handed: unless I have sent its answer already, after any correction, "
                       f"it is still to do: "
                       f"{', '.join(self.asked)}."
                       if self.asked else ""))}]


INBOX_NAMED = 8       # inbox messages of the running cycle named to a reply
SPEC = {"type": "function", "function": {
    "name": "background_work",
    "description": "My autonomous cycle can be at work while we talk. status: what it is doing now. tell: give it a new or "
                   "changed instruction for the work it is doing, read at its next step. stop: end that work, only when "
                   "the operator asks. With task, tell corrects and stop withdraws that one piece of queued work, begun "
                   "or not, and the rest of the cycle goes on. New work goes to queue_for_next_cycle.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "tell", "stop"]},
        "text": {"type": "string", "description": "tell: the instruction, in full. stop: why, in the operator's words."},
        "task": {"type": "string", "description": "the inbox file queue_for_next_cycle named, when it is about that work"}},
        "required": ["action"]}}}
NONE = ("No cycle of mine is running now. What was done is in my journal; work still to do goes to "
        "queue_for_next_cycle.")


def _waiting(root: Path) -> str:
    """The queued work no cycle has in front of it, for a status; "" with none."""
    from .live import headers, is_queued
    mine, rows = in_hand(root), []
    for path in sorted((Path(root) / "inbox").glob("*-from-self.md")):
        try:
            text = "" if path.is_symlink() or path.name in mine else path.read_text(errors="replace")
        except OSError:
            continue
        if text and is_queued(path.name, text):
            rows.append(f"- inbox/{path.name}: {' '.join(headers(text)[1].split())[:120]}")
    more = f"\n- and {len(rows) - INBOX_NAMED} more" if len(rows) > INBOX_NAMED else ""
    return "\nQueued work not begun yet:\n" + "\n".join(rows[:INBOX_NAMED]) + more if rows else ""


def _one_task(root: Path, talk_id: str, action: str, task: str, text: str) -> str:
    """tell or stop about one queued message, whether a cycle has begun it or not. The file is changed or archived here in
    both cases, so a cycle that reads no note of mine any more, or a later one, never does it the old way."""
    from .live import archive_inbox, is_queued
    from .state import State, _atomic_write, mind_lock
    name = task.removeprefix("inbox/")
    path = Path(root) / "inbox" / name
    with mind_lock(Path(root)):        # a cycle takes, rewrites and archives queued work under it too (live.py)
        try:
            if "/" in name or path.is_symlink() or not is_queued(name, was := path.read_text()):
                return f"ERROR: {task} is not queued work of mine"
            if action == "tell":       # first, where a cycle's opening list of its inbox shows it
                head, sep, body = was.partition("\n\n")
                # what was written in the conversation so far answers it as it was
                head = re.sub(r"(?m)^Conversation-Written:[^\n]*\n?", "", head).rstrip("\n")
                _atomic_write(path, f"{head}{sep}Correction, which comes before what is below: {text[:TELL_CHARS]}\n\n{body}")
        except FileNotFoundError:
            return (f"ERROR: inbox/{name} is not waiting any more: it is done, or was withdrawn. read_thread shows what "
                    "came of it.")
        except OSError as e:
            return f"ERROR: inbox/{name} could not be changed: {e}"
        begun = name in in_hand(root)
        if action == "stop":
            archive_inbox(State(Path(root)), [name])
        if begun:
            told = leave(root, "tell" if action == "tell" else "withdrawn", talk_id, text=text[:TELL_CHARS], file=name)
    done, seen = ("corrected", "reads it") if action == "tell" else ("withdrawn", "leaves it")
    return f"inbox/{name} is {done}" + (", before it was begun." if not begun else f"; my cycle {seen} at its next step." if told else
                                        "; my cycle has it in hand and could not be told, so it may still answer it as it was.")


def control(root: Path, talk_id: str, args: dict) -> str:
    action, text, task = args.get("action"), *(str(args.get(k) or "").strip() for k in ("text", "task"))
    if action not in ("status", "tell", "stop"):
        return "ERROR: action must be status, tell or stop"
    if task and action != "status":
        return _one_task(root, talk_id, action, task, text) if text else f"ERROR: {action} needs text"
    now = running(root)
    if now is None:
        return NONE + (_waiting(root) if action == "status" else "")
    if action == "status":
        goal = str(now.get("goal") or "").strip()
        doing = f"using {now['tool']}" if now.get("tool") else str(now.get("phase") or "starting")
        return (f"My cycle has been working for {max(0, time.time() - float(now.get('started') or time.time())) / 60:.0f} "
                f"min{'' if beside(root) is not None else ' and waits while I reply'}. Goal: {goal or 'not chosen yet'}. Now: {doing}" + (f", step {now['step']}" if now.get("step") else "")
                + "." + _waiting(root))
    if not text:
        return f"ERROR: {action} needs text"
    if not leave(root, action, talk_id, text=text[:TELL_CHARS]):
        return NONE
    return ("Left for my cycle: it reads this at its next step." if action == "tell" else
            "My cycle is told to stop: it ends at its next step and writes down what is done.")

"""The sentences my runtime puts in, beside or in place of a tool result, and the check that none is saved as content.

A plan's model writes scripts that hand one tool's result to another, and a script cannot tell my file's words from my
runtime's: it saved the list of calls, a refusal or a cut's marker into a file as if they were the file's own. Nothing
a tool returns makes such a script stop, so every tool that writes what I give it looks here first (`held_in`).

A pattern matches a whole finished sentence, with its numbers and names filled in, never a fragment: my own code and
its docs, which hold the unfinished form, and a note that quotes a few words of one stay writable. The marker of a cut
is short and often quoted, so it counts only where the runtime puts it: alone on its line, and never where a program
writes the line break as \\n. Every part of a pattern has a limit: a write is looked at while the operator waits.
"""
from __future__ import annotations

import bisect
import json
import re
from collections import Counter

REPEATED = ("(not run again) You just called {name} with exactly these arguments, and its result is the one above "
            "— running it again cannot change it. Use that result, or do something different.")
REPEATED_STOP = ("(stopped) The same call kept coming back: the work ends here "
                 "so the loop does not go on.")
REPEATED_SKIPPED = ("(not run) The same call kept coming back, which ended the work: "
                    "nothing else is run.")
OVERTAKEN = ("(not run) The operator talked with me before this call's turn came, and my files may have changed since I "
             "chose it. Call it again if it is still right.")
TURNS_LEFT = ("[supervisor] {remaining} turns left{minutes}: "
              "close what you opened.")
LOOP_NOTE = ("[loop guard] These calls added no new evidence. Try a different hypothesis, a different source, "
             "or an honest stop: finish with what is known.")
# The supervisor's, for a call that reached a plan's session too late (planchannel's backends).
LATE = ("not run: repeat this call "
        "after the other results arrive")

# What each tool that writes a file of mine is given to write, and the file it replaces (append-only ones: none). `run`
# and my plugins write too: a command or an argument may carry the text.
WRITTEN = {"write_file": ("content",), "append_file": ("content",), "remember": ("fact",), "rewrite_facts": ("facts",),
           "write_digest": ("text",), "update_self_model": ("text",), "update_personality": ("text",),
           "commit_to": ("promise", "criterion"), "run": ("command",), "set_config": ("value",)}
# Tools of a cycle and of sleep that keep what I tell them, in any argument: refused as a write is.
KEPT = {"settle_commitment", "open_project", "close_project", "propose_drive_amendment", "close_correction", "close_surprise",
        "record_correction", "plan_improvement", "close_improvement"}
# These may be the last call I get: never refused, the notice is left out of what they keep (`without`).
QUOTES = {"write_file", "append_file", "write_digest"}      # with quote=true
NEVER_REFUSED = {"declare_intent", "finish_cycle", "queue_for_next_cycle"}
LEFT_OUT = "[a SHAFT notice, left out]"
REPLACED = {"rewrite_facts": "memory/facts.md", "update_self_model": "self/self.md",
            "update_personality": "self/personality.md"}

ANY = r"[\s\S]{1,500}?"


def _finished(sentence: str, **parts: str) -> str:
    """The pattern of a sentence above with its {parts} filled in, however its words are wrapped."""
    out = "".join(parts[p[1:-1]] if re.fullmatch(r"\{\w+\}", p) else re.escape(p)
                  for p in re.split(r"(\{\w+\})", sentence))
    return out.replace(r"\ ", r"\s+")


SENTENCES = re.compile("|".join(f"(?:{p})" for p in (
    _finished(REPEATED, name=r"[^\s{}]{1,200}"), _finished(REPEATED_STOP), _finished(REPEATED_SKIPPED), _finished(OVERTAKEN),
    _finished(TURNS_LEFT, remaining=r"\d+", minutes=r"(?:\s+\(about\s+\d+\s+minutes\))?"),
    _finished(LOOP_NOTE), _finished(LATE),
    # agent.call_ledger, workspace.broadcast, surprises.note
    r"\[runtime\]\s+Calls\s+actually\s+made\s+so\s+far\s+this\s+(?:reply|cycle)\s+\(step\s+\d+(?:\s+of\s+\d+)?\),"
    r"\s+from\s+my\s+tool\s+log:\s+[^\s{][\s\S]{0,900}?\.\s+File\s+writes:\s+[^\s{][^\n]{0,120}",
    rf"\[runtime\]\s+In\s+focus:\s+\w+\s{ANY}:(?:\s|$)[^\n]{{0,200}}",
    rf"\[unexpected:\s+[a-z_]+(?:\s\({ANY}\))?;\s+you\s+expected:\s+(?:nothing\s+stated\s+about\s+this"
    r'|"[\s\S]{0,400}?["…])\]',
    # agent.shrink, for a long result of an earlier turn
    r"\[shrunk:\s[\s\S]{1,600}?\s\(\d+\s+characters,\s+from\s+a\s+turn\s+more\s+than\s+\d+\s+turns\s+ago\);\s+read_file\s+\S{1,200}\s+for\s+all\s+of\s+it\]",
    # cards.py and tools._corrections_first: a call held until I have read what it shows
    rf"\(held,\s+not\s+run\s+yet\)\s+(?:Before\s+this\s+runs\s+—\s+my\s+record\s+of\s+(?=\S){ANY}(?<=\S)\s+in\s+the\s+last\s+\d+\s+days"
    rf"|The\s+same\s+kind\s+of\s+action\s+\([^{{][\s\S]{{0,500}}?\)\s+was\s+held\s+earlier"
    rf"|A\s+message\s+to\s+the\s+operator\s+was\s+held\s+earlier\s+in\s+this\s+reply\s+with\s+my"
    rf"|Before\s+this\s+goes\s+to\s+the\s+operator,\s+my\s+corrections\s+closest\s+to\s+it\s+\(searched)",
)))
# To take one out (`without`): how each begins, and where one ends for certain. Of any other only the beginning goes: a
# piece of a notice left behind does less harm than a sentence of mine lost with it.
BEGINS = re.compile(r"\[runtime\](?:\s+In\s+focus:)?|\[supervisor\]|\[loop\s+guard\]|\[unexpected:|\[shrunk:|\(held,\s+not\s+run\s+yet\)"
                    r"|\(stopped\)|\(not\s+run(?:\s+again)?\)|not\s+run:|\[…|\[\.\.\.")
LEFT = r"\s+Envelope:\s+(?:\d+\s+of\s+\d+\s+supervisor\s+calls\s+left(?:;\s+about\s+\d+\s+minutes\s+left)?|about\s+\d+\s+minutes\s+left)\."
CALL = r"[\w.-]+(?:\s+→\s+[^\s,]+)?(?:\s+\((?:ERROR|repeat,\s+not\s+run)\))?(?:\s+×\d+)?"
HELD = r"\(held,\s+not\s+run\s+yet\)\s+"
ENDS = re.compile("|".join(f"(?:{p})" for p in (
    _finished(REPEATED, name=r"[^\s{}]{1,200}"), _finished(REPEATED_STOP), _finished(REPEATED_SKIPPED), _finished(OVERTAKEN),
    _finished(TURNS_LEFT, remaining=r"\d+", minutes=r"(?:\s+\(about\s+\d+\s+minutes\))?"), _finished(LOOP_NOTE), _finished(LATE),
    # its list of files ends nowhere for certain: it stays
    r"\[runtime\]\s+Calls\s+actually\s+made\s+so\s+far\s+this\s+\w+\s+\([^()\n]{1,40}\),\s+from\s+my\s+tool\s+log:"
    rf"\s+(?:…\s+\d+\s+earlier,\s+)?(?:{CALL}(?:,\s+{CALL})*)\.\s+File\s+writes:(?:\s+none\.(?:{LEFT})?)?",
    r'\[unexpected:\s+[a-z_]+(?:\s\([^\n]{1,500}?\))?;\s+you\s+expected:\s+(?:nothing\s+stated\s+about\s+this|"[^\n]{0,400}?["…])\]',
    r"\[shrunk:\s[^\n]{1,600}?\s\(\d+\s+characters,\s+from\s+a\s+turn\s+more\s+than\s+\d+\s+turns\s+ago\);\s+read_file\s+\S{1,200}\s+for\s+all\s+of\s+it\]",
    HELD + r"Before\s+this\s+runs\s+—\s+my\s+record\s+of\s+[^\n:]{1,200}\s+in\s+the\s+last\s+\d+\s+days:\s+\d+\s+failed,\s+\d+\s+succeeded"
    r"(?:\s+\(last\s+failure\s[^\n]{1,900}\))?\.(?:\n- \d{4}-\d\d-\d\d \d\d:\d\d · goal \"[^\n]{0,1000}?\" · (?:ok|failed: [^\n]{0,1000}?)(?: · \d+s)?"
    r" · (?:not judged|cycle judged [^\n]{1,60})){0,20}\n" + _finished("Call it again to run it anyway, or change course."),
    HELD + _finished("The same kind of action ({kind}) was held earlier in this reply with my record of it; read that first, then "
                     "call it again in my next reply to run it.", kind=r"[^()\n]{1,200}"),
    HELD + _finished("A message to the operator was held earlier in this reply with my corrections; read them first, then send in "
                     "my next reply."),
    HELD + _finished("Before this goes to the operator, my corrections closest to it (searched on its text):"),    # they stay
)))
# What stands for the rest of a cut result: my own (tools.run, read_file) and the supervisor's.
CUTS = re.compile(
    r"^[ \t]*(?:\[… \d+ more characters; read_file\([^\n]+, offset=\d+\)\]"
    r"|\[\.\.\. truncated, \d+ chars total[;,][^\n]*\]"
    r"|\[\.\.\. \w+ was [\d,]+ characters: [\d,]+ cut here; [^\n]+ \.\.\.\]"
    r"|\[\.\.\. (?:cut here: )?\d+ (?:more chars|chars in all)\])[ \t\r]*$", re.M)
READ = r"read_file\((?:'[^'\n]*'|\"[^\"\n]*\"), offset=\d+\)"
CUT = re.compile(                         # one with nothing else in it: only this is taken out
    rf"\[(?:… \d+ more characters; {READ}|\.\.\. (?:cut here: )?\d+ (?:more chars|chars in all)"
    rf"|\.\.\. truncated, \d+ chars total(?:; storage cap: first \d+ chars saved)?; saved to \S+\. Read the rest with {READ}"
    rf"|\.\.\. \w+ was [\d,]+ characters: [\d,]+ cut here; (?:{READ} reads it|past the storage cap, not saved|not saved) \.\.\.)\]")
# How each of them begins, or an escape that may hide it: a text without any is not looked at further.
MAY_HOLD = re.compile(r"\[(?:runtime|supervisor|unexpected|shrunk|loop\s+guard|…|\.\.\.)|\((?:stopped\)|held|not\s+run)|not\s+run:|\\")
# As a program writes them; the last two are an apostrophe in a shell's quoted text.
ESCAPES = {r"\n": "\n", r"\"": '"', r"\u2014": "—", r"\u2026": "…", "'\"'\"'": "'", r"'\''": "'"}
ESCAPED = re.compile("|".join(map(re.escape, ESCAPES)))


def strings(value) -> list[str]:
    """Every string in a JSON value, keys included."""
    found, left = [], [value]
    while left:
        value = left.pop()
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            left += [*value, *value.values()]
        elif isinstance(value, list):
            left += value
    return found


def _json(text: str) -> list[str] | None:
    """The strings of a JSON text, or of one value to a line; None: it is neither."""
    pairs = lambda items: [part for item in items for part in item]   # noqa: E731 — a key given twice keeps both
    for parts in ([text], [line for line in re.split(r"[\r\n]+", text) if MAY_HOLD.search(line)]):      # a line without one is not read
        if not parts:
            continue
        try:
            return [s for part in parts if part.strip() for s in strings(json.loads(part, object_pairs_hook=pairs))]
        except (ValueError, RecursionError):
            pass
    return None


def held_in(text: str, depth: int = 3) -> list[str]:
    """The finished sentences and cut markers in a text, each as often as it is there."""
    if len(text) < 16 or not MAY_HOLD.search(text):          # the shortest has 18 characters
        return []
    inside = _json(text) if depth else None
    if inside is not None:       # each string by itself: two of them never make one sentence
        return [said for part in inside for said in held_in(part, depth - 1)]
    plain = ESCAPED.sub(lambda m: ESCAPES[m[0]], text)
    return [" ".join(m[0].split()) for pattern, where in ((SENTENCES, plain), (CUTS, text)) for m in pattern.finditer(where)]


def added(text: str, before: str = "") -> str:
    """The first of them that a write would add to what the file already holds, or ""."""
    had = Counter(held_in(before)) if before else Counter()
    for sentence in held_in(text):
        if had[sentence]:
            had[sentence] -= 1
        else:
            return sentence
    return ""


class _Pairs(list):
    """The keys and values of a JSON object, one given twice twice."""


class _Number(str):
    """A JSON number as it was written."""


def _names(keys: list[str]) -> list[str]:
    """The keys of an object without their notices: two that were notices stay two."""
    names, taken, count = [], set(keys), Counter()
    for key in keys:
        name = first = without(key)
        while name != key and name in taken:
            count[first] += 1
            name = f"{first} {count[first] + 1}"
        taken.add(name)
        names.append(name)
    return names


def _left_out(value) -> str:
    """The JSON of a value read with _Pairs, without the notices in its strings and keys."""
    if isinstance(value, _Pairs):
        names = _names([k for k, _ in value])
        return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {_left_out(v)}" for k, (_, v) in zip(names, value)) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_left_out, value)) + "]"
    if isinstance(value, _Number):
        return str(value)
    return json.dumps(without(value), ensure_ascii=False)


def without(value):
    """An argument with each notice in its strings replaced by LEFT_OUT; what holds none is given back as it is."""
    if isinstance(value, dict):
        return dict(zip(_names(list(value)), map(without, value.values())))
    if isinstance(value, list):
        return [without(v) for v in value]
    if not isinstance(value, str) or not held_in(value):
        return value
    for parts in ([value], re.split(r"([\r\n]+)", value)):       # JSON, or one value to a line: each string by itself
        try:
            return "".join(_left_out(json.loads(p, object_pairs_hook=_Pairs, parse_int=_Number,
                                                 parse_float=_Number)) if MAY_HOLD.search(p) else p for p in parts)
        except RecursionError:       # too deep to write again: as it is, for as plain text its strings would run together
            return value
        except ValueError:
            pass
    # Found in the text as it reads, taken out of the text as it is: a path's \\n elsewhere in it stays what it was.
    plain, at, starts = [], 0, [(0, 0)]             # where a part of the plain text starts, and where in mine
    size = 0
    for m in ESCAPED.finditer(value):
        plain += value[at:m.start()], ESCAPES[m[0]]
        size += m.start() - at
        starts += (size, m.start()), (size + 1, m.end())
        size, at = size + 1, m.end()
    text = "".join(plain) + value[at:]

    def mine(place: int) -> int:
        there, here = starts[bisect.bisect_right(starts, (place, len(value))) - 1]
        return here + place - there

    begins = [m.start() for m in BEGINS.finditer(text)]
    out, at, place = [], 0, 0
    while m := SENTENCES.search(text, place):
        following = bisect.bisect_right(begins, m.start())
        until = begins[following] if following < len(begins) else len(text)      # never past the start of another
        place = (ENDS.match(text, m.start(), until) or BEGINS.match(text, m.start())).end()
        out += value[at:mine(m.start())], LEFT_OUT
        at = mine(place)
    return CUTS.sub(lambda m: m[0].replace(m[0].strip(), LEFT_OUT) if CUT.fullmatch(m[0].strip()) else m[0], "".join(out) + value[at:])


# A shell's words, as shlex.split gives them, which took 8 s for one argument of 0.9 MB.
PIECE = r"""[^\s'"\\]+|'[^']*'|"[^"\\]*(?:\\[\s\S][^"\\]*)*"|\\[\s\S]"""
WORD = re.compile(rf"[ \t\r\n]+|(?:{PIECE})+")
PIECES = re.compile(PIECE)
SEARCHERS = {"grep", "egrep", "fgrep", "rg"}
PASSED_TO = SEARCHERS | {"head", "tail", "wc"}      # programs that write no file, whatever they are given


def _said(piece: str) -> str:
    """A piece of a word as the shell reads it."""
    return (piece[1:-1] if piece[0] == "'" else re.sub(r'\\(["\\])', r"\1", piece[1:-1]) if piece[0] == '"' else
            piece[1:] if piece[0] == "\\" else piece)


def _arguments(command: str) -> list[str]:
    """The same words, with a redirect or a pipe written against one of them (…>file) taken off it."""
    found = []
    for m in WORD.finditer(command):
        found.append([])
        for piece in PIECES.findall(m[0]):
            first, *more = [_said(piece)] if piece[0] in "'\"\\" else re.split(r"[<>|;&()]+", piece)
            found[-1].append(first)
            found += [[part] for part in more]
    return ["".join(parts) for parts in found]


def _words(command: str) -> list[str]:
    """The command's words without their quotes; none when a quote is left open."""
    words, end = [], 0
    for m in WORD.finditer(command):
        if m.start() != end:
            return []
        end = m.end()
        if m[0][0] not in " \t\r\n":
            words.append("".join(map(_said, PIECES.findall(m[0]))))
    return words if end == len(command) else []


def only_searches(command: str) -> bool:
    """A grep, or greps piped into one another: a notice in it is what I look for, and nothing is written."""
    bare = re.sub(r"""'[^']*'|"[^"$`\\]*"|\\[^\n]""", "Q", command.strip())
    if re.search(r"""[<>;&`$\n'"(){}\\#]""", bare):         # a comment may hide a quote, and so the lines after it
        return False
    first, *rest = [(part.split() or [""])[0] for part in bare.split("|")]
    return (first in SEARCHERS and all(p in PASSED_TO for p in rest)       # rg runs another program for these two
            and not any(w.startswith(("--pre", "--hostname-bin")) for w in _words(command)))


def in_command(command: str) -> list[str]:
    """A shell command, and what its quoted arguments say once the shell has read them."""
    words = _words(command) if re.search(r"""['"\\]""", command) or MAY_HOLD.search(command) else []
    return [command, *(w for w in words if "\n" in w or '"' in w or "\\" in w or SENTENCES.search(w)),
            *(w for w in (_arguments(command) if words else []) if CUTS.search(w))]

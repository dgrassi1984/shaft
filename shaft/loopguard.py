"""Effect-loop shadow guard and read-only episode replay report (#103); which repeated calls run again."""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from . import images, surprises
from .notices import LOOP_NOTE
from .tools import STATE_CHANGING

# Target table, in priority order. Pagination arguments never define a new family.
# Tools                         Argument             Normalisation
# any tool with path            path                 lexical POSIX path (no filesystem access)
# else any tool with url        url                  lowercase host + lexical path, no query/fragment
# else any tool with query/q    query or q           sorted lowercase words, minus request filler
# else plugin/other tools       plugin/name, else tool name; opaque arguments are not interpreted
QUERY_FILLER = {"please", "find", "search", "for", "look", "up", "the", "a", "an"}
VOLATILE = re.compile(
    r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?'
    r'|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b'
    r'|\b(?:request_id|trace_id|id)\s*[:=]\s*[\w-]+')
VOLATILE_KEYS = {"id", "request_id", "trace_id", "timestamp", "ts", "created_at", "updated_at"}
NOTE = LOOP_NOTE

# Tools that only read. The same call straight after itself runs again and returns the real result: a plan's model
# writes scripts that call my tools, and one that read a note to edit it was handed "(not run again)…" instead. It
# gave up and the reply ended without an answer, or it saved that sentence over the note. A status asked for again
# may also have changed. Any tool not named here may act or cost money (a search is paid, remarkable_read files what
# it read), and a repeat of it is never run.
READS = frozenset({
    "read_file", "list_files", "search_memory", "search_corrections", "history", "fetch_page",
    "http_request", "record", "read_thread", "mail_search", "mail_read", "mail_drafts", "drive_search", "drive_read",
    "gdoc_list", "gdoc_read", "gchat_search", "gchat_read", "messenger_search", "messenger_read", "calendar_events",
    "calendar_event", "meeting_search", "meeting_read", "browser_tabs", "browser_read", "browser_look", "contacts",
    "contact_read", "cloud_read", "apple_reminders_read", "reminder_list", "remarkable_list",
    "card_list", "secret_list", "ssh_hosts", "shortcut_list", "printer_list", "list_instances", "archive_find", "archive_read",
})
SPILLED = re.compile(r"\.tmp/outputs/output-\w+\.txt")   # a long result is saved under a new name each time


# A request that carries a key may be paid for, and an address that carries one may act when it is called (a hook, an
# unsubscribe link). A key travels in auth, in a header, or in the address: its user part, a parameter, a part of the
# path. No rule knows every key; when in doubt it is one, and the repeat is not run.
PLAIN_HEADERS = {"accept", "accept-language", "user-agent", "cache-control", "range", "if-none-match", "if-modified-since"}
KEY_WORDS = {"key", "keys", "auth", "oauth", "authorization", "authorisation", "bearer", "jwt", "token", "secret", "signature",
             "sig", "password", "passwd", "passphrase", "pass", "pwd", "credential", "credentials", "access", "session", "sid",
             "code", "hash", "ticket", "otp"}
KEY_GLUED = re.compile(r"(?:token|secret|password|(?:api|app|auth|access|session|private|client|subscription|license)(?:key|id))$")
WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def _names_key(text: str) -> bool:
    words = [w.lower() for w in WORD.findall(text)]
    return any(w in KEY_WORDS or KEY_GLUED.search(w) for w in words)


def _random(text: str) -> bool:
    """Whether a part of the text looks generated: letters and digits mixed, long, or in several pieces (a UUID). The
    words and the year of a page's title are not."""
    for token in re.findall(r"[\w-]{20,}", text):
        mixed = [p for p in re.split(r"[-_]", token) if re.search(r"\d", p) and re.search(r"[A-Za-z]", p) and len(p) > 3]
        if len(mixed) > 1 or any(len(p) >= 16 for p in mixed):
            return True
    return False


def _keyless(url) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        parts.port                            # a bad one raises
        params = parse_qsl(parts.query + "&" + parts.fragment, keep_blank_values=True)
    except ValueError:
        return False
    path = unquote(parts.path)
    return not ("@" in parts.netloc or any(_names_key(name) or _random(value) for name, value in params)
                or _random(path) or any(p in KEY_WORDS or KEY_GLUED.search(re.sub(r"[-_]", "", p)) for p in path.lower().split("/")))


def _plain_headers(headers) -> bool:
    return not headers or isinstance(headers, dict) and all(
        k.lower() in PLAIN_HEADERS and isinstance(v, str) and not _names_key(v) and not _random(v)
        and not re.search(r"\bbasic\s", v, re.I) for k, v in headers.items())


def only_reads(tool: str, arguments: str) -> bool:
    """Whether a call may run again straight after itself: it changes nothing and costs nothing."""
    if tool not in READS:
        return False
    try:
        args = json.loads(arguments or "{}")
    except (ValueError, RecursionError):
        return False
    if not isinstance(args, dict):
        return False
    if tool == "http_request":
        return (str(args.get("method") or "GET").upper() in ("GET", "HEAD") and _keyless(args.get("url", ""))
                and args.get("body") in (None, "") and not any(args.get(k) for k in ("auth", "body_file", "save_to"))
                and _plain_headers(args.get("headers")))
    if tool == "fetch_page":
        return _keyless(args.get("url", ""))
    return not (tool == "history" and args.get("save_as"))


def same_result(before: str | None, now: str) -> bool:
    """Whether a call that ran again returned what it had returned, apart from times and ids."""
    def plain(text: str) -> str:
        return " ".join(VOLATILE.sub("<volatile>", SPILLED.sub("", text)).split())
    return before is not None and plain(before) == plain(now)


def target(tool: str, args: dict) -> str:
    if "path" in args:
        path = posixpath.normpath(str(args["path"]))
        if tool in {"view_image", "describe_image"} and args.get("zone") is not None:
            try:
                return images.named(path, images.validate_zone(args["zone"]))
            except ValueError:
                pass  # An invalid zone is a failed look at this path.
        return path
    if "url" in args:
        try:
            url = urlsplit(str(args["url"]))
        except ValueError:
            return str(args["url"]).strip()
        return url.netloc.lower() + posixpath.normpath(url.path or "/")
    if "query" in args or "q" in args:
        words = re.findall(r"\w+", str(args.get("query", args.get("q", ""))).casefold())
        return " ".join(sorted(set(words) - QUERY_FILLER))
    if "command" in args:   # a shell run: its program and subcommand, so unrelated commands are not one family
        return " ".join(str(args["command"]).split()[:2])
    return str(args.get("plugin", args.get("name", tool)))


def _stable(value):
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k.casefold() not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    if isinstance(value, str):
        return " ".join(VOLATILE.sub("<volatile>", value).split())
    return value


def signature(tool: str, arguments: str, result: str) -> tuple[str, str, str]:
    """#103: tool, target and shared surprise flag, otherwise a stable result digest."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        args = {}
    obj = target(tool, args if isinstance(args, dict) else {})
    hit = surprises.flag(result)
    # the call's own words echoed back ("no results for …") are not evidence: a reworded retry of the same nothing
    # compares equal
    for v in sorted({str(v) for v in (args.values() if isinstance(args, dict) else []) if len(str(v)) >= 3}
                    | ({obj} if len(obj) >= 3 else set()), key=len, reverse=True):
        result = result.replace(v, "<arg>")
    try:
        value = json.loads(result)
    except ValueError:
        value = result
    stable = json.dumps(_stable(value), sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(stable.encode()).hexdigest()
    observation = ":".join(hit) if hit else digest
    return tool, obj, observation


class Guard:
    def __init__(self, mode: str = "shadow", rounds: int = 3):
        self.mode = mode
        self.limit = max(1, rounds)
        self.seen: dict[tuple[str, str], set[str]] = {}
        self.failed: set[tuple[str, str]] = set()
        self.last = None
        self.rounds = 0
        self.events: list[dict] = []

    def observe(self, tool: str, arguments: str, result: str, turn: int, entry: dict) -> str:
        if self.mode == "off":
            return ""
        sig = signature(tool, arguments, result)
        entry["effect"] = {"turn": turn, "target": sig[1], "observation": sig[2]}
        return self.effect(sig, turn)

    def effect(self, sig: tuple[str, str, str], turn: int) -> str:
        tool, obj, observation = sig
        family = (tool, obj)
        seen = self.seen.setdefault(family, set())
        failure = observation.partition(":")[0] in {
            "error", "empty", "refused", "http_error", "nonzero_exit", "stderr_on_success"}
        # a successful write is new work whatever it answers: remember says "remembered" for every fact it stores
        # (thelos's sleep of 2026-10-27 13:40 stored five that way, and was flagged as a loop)
        writes = not failure and tool in STATE_CHANGING
        unchanged = (observation in seen or (failure and family in self.failed)) and not writes
        # A first failure supplies no evidence; count it as round one. A new successful observation resets it.
        if unchanged:
            self.rounds = self.rounds + 1 if self.last == family else 1
        else:
            self.rounds = 1 if failure else 0
        self.last = family
        seen.add(observation)
        if failure:
            self.failed.add(family)
        if self.rounds < self.limit:
            return ""
        self.events.append({"turn": turn, "family": list(family), "rounds": self.rounds, "would_say": NOTE})
        return "\n\n" + NOTE if self.mode == "on" else ""

    def record(self) -> dict:
        return {"loop_shadow": self.events} if self.events else {}


def report(episodes: list[dict], rounds: int = 3) -> dict:
    """#103: replay without tools; FPR is flagged legitimate episodes / labelled legitimate episodes.

    Operators label episodes with loop_expected=false (legitimate) or true (planted/confirmed loop).
    Unlabelled episodes are counted, but cannot establish a false-positive rate.
    """
    flagged = legitimate = false_positives = labelled_loops = caught = 0
    for episode in episodes:
        guard = Guard(rounds=rounds)
        entries = episode.get("tools", [])
        signed = any("effect" in entry for entry in entries)
        for turn, entry in enumerate(entries, 1):
            result = str(entry.get("result", ""))
            if result.startswith(("(repeat: not run)", "(held,")):
                continue
            if ((signed and "effect" not in entry)
                    or entry["tool"] in {"declare_intent", "confirm_confidence", "finish_cycle"}):
                guard.last, guard.rounds = None, 0
                continue
            if effect := entry.get("effect"):
                guard.effect((entry["tool"], effect["target"], effect["observation"]), effect["turn"])
            else:
                guard.observe(entry["tool"], entry.get("args", "{}"), result, turn, {})
        fired = bool(guard.events)
        flagged += fired
        if episode.get("loop_expected") is False:
            legitimate += 1
            false_positives += fired
        elif episode.get("loop_expected") is True:
            labelled_loops += 1
            caught += fired
    return {"episodes": len(episodes), "flagged": flagged, "legitimate": legitimate,
            "false_positives": false_positives,
            "false_positive_rate": false_positives / legitimate if legitimate else None,
            "labelled_loops": labelled_loops, "caught_loops": caught}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["report"])
    parser.add_argument("episodes", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not args.episodes.is_dir() or args.rounds < 1:
        parser.error("episodes must be a directory and --rounds must be positive")
    episodes = []
    for path in sorted(args.episodes.glob("*.jsonl")):
        episodes.extend(json.loads(line) for line in path.read_text().split("\n") if line.strip())
    print(json.dumps(report(episodes, args.rounds), sort_keys=True))


if __name__ == "__main__":
    main()

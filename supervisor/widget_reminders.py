"""Apple Reminders summaries and ticks for the paired app API."""
import json
import threading
import time
from collections import Counter
from concurrent.futures import Future

from . import apple_reminders as ar, artifacts, core, page_draw

READ_S = 3
_reading = threading.Lock()
_reader_errors = (ar.ReaderError, OSError, ValueError, KeyError, TypeError, AttributeError)


def _revision(rows):
    return "r." + artifacts.state_digest(json.dumps(rows, sort_keys=True))


def _hits(identifier, rows):
    key = identifier.casefold()
    exact = [row for row in rows if row["id"].casefold() == key]
    return exact or [row for row in rows if row["id"].casefold().startswith(key)]


def _read(allowed, rows, deadline):
    def call(read, *args):
        if time.monotonic() >= deadline:
            raise TimeoutError
        return read(*args)

    lists = {row["id"]: row["writable"] for row in call(ar.lists)
             if allowed is None or row["id"] in allowed}
    if not lists:
        return {}
    opened = [row for row in call(ar.items, list(lists)) if row["list"] in lists and not row["completed"]]
    matches = {item["reminder"]: _hits(item["reminder"], opened)
               for item in rows if "reminder" in item}
    missing = [key for key, hits in matches.items() if not hits]
    if missing:
        completed = [row for row in call(ar.items, list(lists), True) if row["list"] in lists and row["completed"]]
        matches.update((key, _hits(key, completed)) for key in missing)
    return {key: hits[0] for key, hits in matches.items()
            if len(hits) == 1 and (hits[0]["completed"] or lists[hits[0]["list"]])}


def _snapshot(allowed, rows, deadline):
    # Keep one read in flight. The widget can stop waiting without interrupting the shared reader.
    result = Future()

    def read():
        try:
            matches = _read(allowed, rows, deadline)
        except Exception as e:
            _reading.release()
            result.set_exception(e)
        else:
            _reading.release()
            result.set_result(matches)

    remaining = deadline - time.monotonic()
    if remaining <= 0 or not _reading.acquire(timeout=remaining):
        raise TimeoutError
    try:
        threading.Thread(target=read, daemon=True).start()
    except RuntimeError:
        _reading.release()
        raise TimeoutError from None
    return result.result(timeout=max(0, deadline - time.monotonic()))


def _match(item, matches):
    row = matches.get(item.get("reminder"))
    if row and ar.normalize(" ".join(row["title"].split())[:200]) == ar.normalize(item["text"]):
        return row
    return None


def overlay(name, summary, *, ticked=None, deadline=None):
    rows = summary.get("items", [])
    if not any("reminder" in item for item in rows):
        return summary
    counts = Counter(ar.normalize(item["text"]) for item in rows)
    matches = {}
    try:
        grants = core.apple_reminders_grants(name)
        if grants:
            if deadline is None:
                deadline = time.monotonic() + READ_S
            matches = _snapshot(ar.allowed_ids(grants), rows, deadline)
        shown, eligible = [], []
        for item in rows:
            row = _match(item, matches)
            if item["text"] == ticked or (row and row["completed"]):
                item = {**item, "done": True}
            elif row and not item.get("done") and not row.get("repeats") and counts[ar.normalize(item["text"])] == 1:
                eligible.append(item["text"])
            shown.append(item)
    except _reader_errors:
        shown = [{**item, "done": True} if item["text"] == ticked else item for item in rows]
        eligible = []
    return {**summary, "items": shown, "tickable": eligible, "rev": _revision(rows)}


def tick(name, slug, text, rev):
    found = artifacts.summary(name, slug)
    if found is None:
        raise page_draw.Changed("The page changed.")
    summary, mtime, problem, _ = artifacts.widget(name, slug, found)
    rows = summary.get("items", [])
    named = [item for item in rows if ar.normalize(item["text"]) == ar.normalize(text)]
    if problem or _revision(rows) != rev or len(named) != 1 or "reminder" not in named[0]:
        raise page_draw.Changed("The widget summary changed.")
    deadline = time.monotonic() + READ_S
    try:
        grants = core.apple_reminders_grants(name)
        allowed = ar.allowed_ids(grants)
        row = _match(named[0], _snapshot(allowed, named, deadline)) if grants else None
    except _reader_errors:
        raise page_draw.NotDrawn("Apple Reminders did not answer") from None
    # A repeating reminder keeps its id for the next time: a tap sent twice would complete that too
    if row is None or row.get("repeats"):
        raise page_draw.Changed("The reminder changed or is no longer available.")
    if not row["completed"]:
        with core.apple_reminders_lock(name):
            current = ar.allowed_ids(core.apple_reminders_grants(name))
            if current != allowed:
                raise page_draw.Changed("The Apple Reminders grant changed.")
            try:
                saved = ar.edit([row["id"]], {"completed": True, "expected_title": row["title"]}, allowed)
                if len(saved) != 1 or saved[0]["id"] != row["id"]:
                    raise ValueError
            except _reader_errors:
                raise page_draw.NotTicked("Apple Reminders did not confirm the tick. Read the list before trying again.") from None
    return found["title"], overlay(name, summary, ticked=named[0]["text"], deadline=deadline), mtime

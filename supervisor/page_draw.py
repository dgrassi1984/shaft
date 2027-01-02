"""Read what an artifact page shows, without anyone opening it: the iPhone widget's list or text when the page has
published none (artifacts.widget). Stdlib only.

Much of a page is there only once its scripts have run on data.json and its saved state, so it is opened in the shared
headless Chromium (browser.py), and what it then shows is read: what it gives SHAFT.widget, or its checkboxes, or its
text. The page is untrusted code: it runs in a sandbox of its own (sandbox.page_profile) with no network, nothing of the
operator's home or of the instance to read, and a folder that is deleted after. SHAFT.state answers from a copy: what the
page saves while it is read or trial-ticked is dropped. An operator's tick returns staged state only after the
page opens again with exactly that item done.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

from . import artifacts, browser, sandbox
from .core import HOME

DEADLINE_S = 6.0        # with the wait for another page's turn: the app gives its request 10 seconds
MAX_ANSWER = 1 << 20     # of the browser: what READ_JS gives is far less, but the page could make it anything
_turn = threading.Lock()                  # one browser at a time
_queue: list[None] = []                   # one entry for each read or tick that waits for it
PREFIX = "shaft-page-draw-"               # a read's folder, in the per-user temp folder
OWNER = "owner"                           # the file in it that its server keeps locked


class NotDrawn(Exception):
    """The page could not be read this time (too slow, the browser failed)."""


class Busy(NotDrawn):
    """Other pages took the time: nothing about this one."""


class NoBrowser(NotDrawn):
    """There is no shared Chromium on this Mac (shaft browser install)."""


class Changed(Exception):
    """The requested open row is missing or ambiguous."""


class NotTicked(Exception):
    """The press could not be kept."""


# The host answers on a copy. Only writes made after the press starts can be kept.
HOST_JS = """(text => {
    const state = Object.assign(Object.create(null), JSON.parse(text));
    let widget = null, published = false, proposed = false, edits = null;
    const ask = async m => {
        if (m.op !== 'get' && m.key === 'shaft.widget') {
            published = true;
            widget = m.op === 'set' ? m.json : null;
        } else if (m.op === 'set' || m.op === 'remove') {
            if (edits) edits.push([m.key, m.op, m.op === 'set' ? m.json : null]);
            if (m.op === 'set') state[m.key] = JSON.parse(m.json);
            else delete state[m.key];
        }
        return {json: JSON.stringify(state)};
    };
    const propose = async () => { proposed = true; throw new Error('The widget cannot send a message'); };
    Object.defineProperty(window, 'webkit', {value: {messageHandlers: {
        shaftState: {postMessage: ask}, shaftPropose: {postMessage: propose}
    }}});
    Object.defineProperty(window, 'shaftSaid', {value: Object.freeze({
        get widget() { return widget; },
        get published() { return published; },
        begin() {
            if (edits === null) { edits = []; proposed = false; }
            const effects = () => ({published, proposed, edits: edits.map(edit => [...edit])});
            effects.count = () => edits.length;
            return effects;
        }
    })});
    window.alert = () => {};
    window.confirm = () => false;
    window.prompt = () => null;
})"""

# After it: wait until the page stops changing, then read it. Only what is on show counts. A checkbox is a list's when it
# is in a list or a table, or has others like it above or below: one alone, or some in a line, are the page's filters.
READ_JS = """(async (mode, wanted) => {
    const quiet = most => new Promise(done => {
        const end = () => { watch.disconnect(); done(); };
        const watch = new MutationObserver(() => { clearTimeout(still); still = setTimeout(end, 300); });
        let still = setTimeout(end, 300);
        setTimeout(end, most);
        watch.observe(document, {childList: true, characterData: true, attributes: true, subtree: true});
    });
    const began = performance.now(), left = () => 3500 - (performance.now() - began);
    // Little more than one short line that says the rest is coming, in any language ("Loading…", "Un attimo...")
    const loading = () => {
        const all = (document.body ? document.body.innerText : '').split('\\n').map(l => l.trim()).filter(Boolean);
        return window.shaftSaid.widget == null && all.length <= 3 && !document.querySelector('input[type=checkbox]')
            && all.some(l => l.length <= 40 && /(…|\\.\\.\\.)$|^(loading|please wait|caricamento|attendere)\\b/i.test(l));
    };
    await quiet(2500);
    while (loading() && left() > 0) {
        await new Promise(next => setTimeout(next, 100));
        if (!loading()) await quiet(Math.max(300, left()));
    }
    if (loading()) return JSON.stringify({loading: true});
    const BOX = 'input[type=checkbox],[role=checkbox]';
    const ROW = 'li,tr,[role=listitem],[role=row],[role=option]';
    const CONTROLS = 'button,select,textarea,input,[role=button],[role=tab],nav,script,style,noscript,template';
    const line = text => (text || '').replace(/\\s+/g, ' ').trim();
    const cut = (text, n) => {
        const all = Array.from(text);
        return all.length <= n ? text : all.slice(0, n - 1).join('').replace(/\\s+\\S*$/, '') + '…';
    };
    const shown = el => el.checkVisibility({visibilityProperty: true});
    const words = el => {                                   // its visible text, without the controls in it
        const hidden = [...el.querySelectorAll(CONTROLS)].map(c => [c, c.style.display]);
        for (const [c] of hidden) c.style.display = 'none';
        const text = line(el.innerText);
        for (const [c, was] of hidden) c.style.display = was;
        return text;
    };
    const struck = el => [el, ...el.querySelectorAll('*')].some(e => shown(e)       // most of it, not an old price
        && getComputedStyle(e).textDecorationLine.includes('line-through') && words(e).length * 2 > words(el).length);
    const stacked = el => [...(el.parentElement ? el.parentElement.children : [])].some(c => c !== el
        && c.tagName === el.tagName && (c.matches(BOX) || c.querySelectorAll(BOX).length === 1)
        && Math.abs(c.getBoundingClientRect().top - el.getBoundingClientRect().top) > 4);

    let rows = [];
    for (const box of document.querySelectorAll(BOX)) {
        if (box.closest('nav,thead,th')) continue;              // "select all"
        const row = box.closest(ROW), alone = row && row.querySelectorAll(BOX).length === 1;
        const label = box.labels && [...box.labels].find(l => words(l));
        let around = label || (alone ? row : box);
        while (!label && !words(around) && around.parentElement && around.parentElement !== document.body
            && around.parentElement.querySelectorAll(BOX).length === 1) around = around.parentElement;
        if (!shown(around) && !shown(row || around)) continue;
        const text = words(around) || line(box.getAttribute('aria-label'));
        const done = box.matches('input') ? box.checked : box.getAttribute('aria-checked') === 'true';
        if (text && (row || stacked(around))) rows.push({text, done, box});
    }
    const boxes = rows.length > 0;
    if (!boxes) {                                          // a list whose finished items are struck through
        const all = [...document.querySelectorAll('li,[role=listitem]')].filter(e => shown(e) && words(e));
        const lists = new Set(all.filter(struck).map(e => e.parentElement));
        rows = all.filter(e => lists.has(e.parentElement)).map(e => ({text: words(e), done: struck(e)}));
    }

    const host = window.shaftSaid;
    const items = rows.slice(0, 500).map(r => ({text: cut(r.text, 200), done: r.done}));
    const full = () => rows.map(({text, done}) => ({
        text, done, label: cut(text, 200).replace(/[\\s\\u0085\\u001c-\\u001f]+/g, ' ').trim()
    }));
    if (mode === 'press') {
        const before = full();
        const matches = before.map((r, i) => r.label === wanted ? i : -1).filter(i => i >= 0);
        const effects = host.begin();
        const row = matches.length === 1 ? rows[matches[0]] : null;
        if (row && !row.done && typeof row.box?.click === 'function' && !host.published) {
            row.box.click();
            const pressed = performance.now(), since = t => performance.now() - t;
            let count = 0, last = null;
            await quiet(2000);
            // A page may save a moment later: wait for its first save, then until no other comes
            while (since(pressed) < 2000 && (last === null ? since(pressed) < 1200 : since(last) < 500)) {
                if (effects.count() !== count) { count = effects.count(); last = performance.now(); }
                await new Promise(next => setTimeout(next, 50));
            }
        }
        return JSON.stringify({rows: before, boxes, ...effects()});
    }
    const result = {published: host.widget, publication: host.published, boxes, items};
    if (boxes && !host.published) {
        const all = full(), counts = new Map();
        for (const {label} of all) counts.set(label, (counts.get(label) || 0) + 1);
        const labels = all.slice(0, 500).filter(r => !r.done && counts.get(r.label) === 1).map(r => r.label);
        if (labels.length) result.tick_labels = labels;
    }
    if (mode === 'verify') result.rows = full();

    const title = line(document.title).toLowerCase();
    const lines = text => text.split('\\n').map(line).filter(Boolean);
    const heading = document.querySelector('h1');
    const names = [title, heading ? line(heading.innerText).toLowerCase() : ''];
    const whole = document.body ? lines(document.body.innerText) : [];
    for (const c of document.querySelectorAll(CONTROLS + ',label:has(input)')) c.remove();
    const plain = document.body ? lines(document.body.innerText) : [];
    const text = (plain.length ? plain : whole).filter(l => !names.includes(l.toLowerCase()) && /[\\p{L}\\p{N}]/u.test(l))
        .reduce((a, b) => a ? a + (/[.!?:;,…]$/.test(a) ? ' ' : ' · ') + b : b, '');
    return JSON.stringify({...result, text: cut(text, 300)});
})"""


def read(document: str, state: str, ticks: bool = False) -> dict:
    """The assembled page's publication, text, items and `tickable`: whether a press on an open item is kept, None when
    there was no time to try. `ticks`: this page's code has kept one before, so none is tried. Raise NotDrawn."""
    with _browser() as draw:
        found = draw(document, state)
        label = _candidate(found)
        found["tickable"] = bool(label) and (ticks or _trial(draw, document, state, label))
        return found


def tick(document: str, state: str, text: str) -> tuple[str, dict]:
    """Stage and verify a tick. Return the new state and the widget read from it."""
    with _browser() as draw:
        kept, found = _press(draw, document, state, text)
        found["tickable"] = bool(_candidate(found))
        return kept, found


def _candidate(found: dict) -> str:
    """The first open item that a press can name: the page's own checkbox, its text not repeated."""
    return next(iter(found.get("tick_labels", ())), "")


def _trial(draw, document: str, state: str, label: str) -> bool | None:
    if _queue:                  # another widget waits for its page: that comes first
        return None
    try:
        _press(draw, document, state, label)
    except NotDrawn:
        return None
    except (Changed, NotTicked):
        return False
    return True


def _press(draw, document: str, state: str, text: str) -> tuple[str, dict]:
    before = draw(document, state, "press", text)
    rows = before["rows"]
    matches = [i for i, row in enumerate(rows) if row["label"] == text]
    if len(matches) != 1 or rows[matches[0]]["done"]:
        raise Changed("The open item is missing or has the same text as another item.")
    if not before["boxes"] or before["published"] or before["proposed"] or not before["edits"]:
        raise NotTicked("The press did not save state on its own.")
    try:
        kept = artifacts._pressed_state(state, before["edits"])
    except artifacts.Invalid as e:
        raise NotTicked(str(e)) from None
    if kept == state:
        raise NotTicked("The press did not change saved state.")
    after = draw(document, kept, "verify")
    others = rows[:matches[0]] + rows[matches[0] + 1:]
    # The finished row can move, say when it was done, or go away: a page may hide what is done. So a page that deletes
    # the item counts as done too, as it would when the operator presses its checkbox. No other row may change.
    def count(some: list[dict]) -> Counter:
        return Counter((row["text"], row["done"]) for row in some)
    new, lost = count(after["rows"]) - count(others), count(others) - count(after["rows"])
    if lost or after["publication"] or (after["rows"] and not after["boxes"]):
        raise NotTicked("The press changed more than the item.")
    if new.total() > 1 or any(not done for _, done in new):
        raise NotTicked("The saved state did not tick the item.")
    return kept, after


@contextlib.contextmanager
def _browser():
    ends = time.monotonic() + DEADLINE_S
    chromium = browser.headless()
    if chromium is None:
        raise NoBrowser("no shared Chromium")
    _queue.append(None)
    try:
        mine = _turn.acquire(timeout=max(0.0, ends - time.monotonic()))
    finally:
        _queue.pop()
    if not mine:
        raise Busy("other pages were being read")
    try:
        with tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True) as tmp, \
                open(Path(tmp) / OWNER, "w") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            with _running(Path(tmp).resolve(), chromium, ends) as draw:
                yield draw
    except OSError as e:
        raise NotDrawn(f"the browser did not run ({e})") from None
    finally:
        _turn.release()


def clear_left() -> None:
    """Delete the folders of reads that a stopped server never finished. Called as the web server starts: another
    process's read, or one just starting, is left alone."""
    for folder in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        with contextlib.suppress(OSError):
            st = folder.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or time.time() - st.st_mtime < 60:
                continue
            with contextlib.suppress(FileNotFoundError), open(folder / OWNER) as owner:
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)        # BlockingIOError, an OSError: in use
            shutil.rmtree(folder, ignore_errors=True)


@contextlib.contextmanager
def _running(folder: Path, chromium: Path, ends: float):
    profile = folder / "page.sb"
    profile.write_text(sandbox.page_profile(folder, HOME))
    # --remote-debugging-pipe talks on descriptors 3 and 4. Chromium's own sandbox cannot start inside this one.
    command = ["/bin/sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null 2>&1', "sh", str(chromium), "--no-sandbox",
               "--disable-gpu", "--no-first-run", "--mute-audio", "--window-size=800,1200",
               f"--user-data-dir={folder / 'profile'}", "--remote-debugging-pipe", "about:blank"]
    env = {k: v for k, v in os.environ.items() if k in ("LANG", "TZ")}
    env.update(HOME=str(folder), TMPDIR=str(folder), PATH="/usr/bin:/bin")
    proc = subprocess.Popen(sandbox.wrap(profile, command), cwd=folder, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)

    def stop():
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)

    timer = threading.Timer(max(0.0, ends - time.monotonic()), stop)     # every read and write below then ends
    timer.daemon = True
    timer.start()
    call = _Pipe(proc).call

    def draw(document: str, state: str, mode: str = "read", text: str = "") -> dict:
        if time.monotonic() >= ends:
            raise NotDrawn("the page took too long")
        try:
            target = call("Target.createTarget", url="about:blank")["targetId"]
            session = call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            frame = call("Page.getFrameTree", session)["frameTree"]["frame"]["id"]
            _run(call, session, f"{HOST_JS}({json.dumps(state)})")
            call("Page.setDocumentContent", session, frameId=frame, html=document)
            found = json.loads(_run(call, session, f"{READ_JS}({json.dumps(mode)}, {json.dumps(text)})"))
            call("Target.closeTarget", targetId=target)
            found = _checked_answer(found, mode)
            if time.monotonic() >= ends:
                raise NotDrawn("the page took too long")
            return found
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
            late = time.monotonic() >= ends
            raise NotDrawn("the page took too long" if late else f"the browser answered {type(e).__name__}: {e}") from None

    try:
        yield draw
    finally:
        timer.cancel()
        stop()
        timer.join()            # before the process id is given back: it must not stop another
        proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            with contextlib.suppress(OSError):
                pipe.close()


def _checked_answer(found, mode: str) -> dict:
    def line(value, limit: int) -> bool:
        if not isinstance(value, str) or len(value) > limit:
            return False
        try:
            value.encode()
        except UnicodeEncodeError:
            return False
        return True

    def rows(value, *, full: bool = False) -> bool:
        keys = {"text", "done", "label"} if full else {"text", "done"}
        return isinstance(value, list) and all(
            isinstance(row, dict) and row.keys() == keys and line(row["text"], MAX_ANSWER if full else 200)
            and bool(row["text"].strip()) and isinstance(row["done"], bool)
            and (not full or (line(row["label"], 200) and bool(row["label"].strip()))) for row in value)

    if not isinstance(found, dict):
        raise NotDrawn("the page answered something else")
    if found.keys() == {"loading"} and found["loading"] is True:
        raise NotDrawn("the page was still loading")
    keys = {"boxes", "rows", "published", "proposed", "edits"} if mode == "press" else {
        "boxes", "items", "published", "publication", "text"
    }
    if mode == "verify":
        keys.add("rows")
    if mode != "press" and "tick_labels" in found:
        keys.add("tick_labels")
    if found.keys() != keys:
        raise NotDrawn("the page answered something else")
    valid = isinstance(found.get("boxes"), bool)
    if mode != "read":
        valid = valid and rows(found.get("rows"), full=True)
    if mode == "press":
        edits = found.get("edits")
        valid = valid and isinstance(found.get("published"), bool) and isinstance(found.get("proposed"), bool)
        valid = valid and isinstance(edits, list) and all(
            isinstance(edit, list) and len(edit) == 3 and isinstance(edit[0], str)
            and ((edit[1] == "set" and isinstance(edit[2], str)) or (edit[1] == "remove" and edit[2] is None))
            for edit in edits)
    else:
        items = found.get("items")
        labels = found.get("tick_labels", [])
        valid = (valid and rows(items) and len(items) <= 500 and line(found.get("text"), 300)
                 and "published" in found and (found["published"] is None or line(found["published"], MAX_ANSWER))
                 and isinstance(found.get("publication"), bool) and isinstance(labels, list)
                 and len(labels) <= len(items) and all(line(label, 200) and bool(label.strip()) for label in labels))
    if not valid:
        raise NotDrawn("the page answered something else")
    return found


def _run(call, session: str, script: str):
    answer = call("Runtime.evaluate", session, expression=script, awaitPromise=True, returnByValue=True)
    if "exceptionDetails" in answer:
        raise ValueError(str(answer["exceptionDetails"].get("exception", {}).get("description", "an error"))[:300])
    return answer["result"].get("value")


class _Pipe:
    """Chromium's debugging protocol on a pipe: JSON messages, each ended by a zero byte."""

    def __init__(self, proc: subprocess.Popen):
        self.proc, self.last, self.rest = proc, 0, b""

    def call(self, method: str, session: str = "", **params) -> dict:
        self.last += 1
        message = {"id": self.last, "method": method, "params": params, **({"sessionId": session} if session else {})}
        self.proc.stdin.write(json.dumps(message).encode() + b"\0")
        self.proc.stdin.flush()
        while True:
            answer = json.loads(self._next())
            if answer.get("id") == self.last:
                if "error" in answer:
                    raise ValueError(f"{method}: {answer['error'].get('message')}")
                return answer["result"]

    def _next(self) -> bytes:
        parts, size = [], 0
        while b"\0" not in self.rest:
            parts.append(self.rest)
            size += len(self.rest)
            if size > MAX_ANSWER:
                raise OSError("the answer is too long")
            self.rest = os.read(self.proc.stdout.fileno(), 1 << 16)
            if not self.rest:
                raise OSError("the browser stopped")
        end, self.rest = self.rest.split(b"\0", 1)
        if size + len(end) > MAX_ANSWER:
            raise OSError("the answer is too long")
        return b"".join(parts) + end

"""Read what an artifact page shows, without anyone opening it: the iPhone widget's list or text when the page has
published none (artifacts.widget). Stdlib only.

Much of a page is there only once its scripts have run on data.json and its saved state, so it is opened in the shared
headless Chromium (browser.py), and what it then shows is read: what it gives SHAFT.widget, or its checkboxes, or its
text. The page is untrusted code: it runs in a sandbox of its own (sandbox.page_profile) with no network, nothing of the
operator's home or of the instance to read, and a folder that is deleted after. SHAFT.state answers from a copy: what the
page saves while it is read is dropped. What comes back is checked as a published summary is.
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
from pathlib import Path

from . import browser, sandbox
from .core import HOME

DEADLINE_S = 6.0        # with the wait for another page's turn: the app gives its request 10 seconds
MAX_ANSWER = 1 << 20     # of the browser: what READ_JS gives is far less, but the page could make it anything
_turn = threading.Lock()                  # one browser at a time
PREFIX = "shaft-page-draw-"               # a read's folder, in the per-user temp folder
OWNER = "owner"                           # the file in it that its server keeps locked


class NotDrawn(Exception):
    """The page could not be read this time (too slow, the browser failed)."""


class Busy(NotDrawn):
    """Other pages took the time: nothing about this one."""


class NoBrowser(NotDrawn):
    """There is no shared Chromium on this Mac (shaft browser install)."""


# Before the page: the app's reply handler for SHAFT.state and SHAFT.widget (artifacts.STATE_JS), on a copy of the
# state. A dialog would hold the page for ever.
HOST_JS = """(text => {
    const state = JSON.parse(text), said = {};
    const ask = async m => {
        if (m.op !== 'get' && m.key === 'shaft.widget') said.widget = m.op === 'set' ? m.json : null;
        else if (m.op === 'set') state[m.key] = JSON.parse(m.json);
        else if (m.op === 'remove') delete state[m.key];
        return {json: JSON.stringify(state)};
    };
    Object.defineProperty(window, 'webkit', {value: {messageHandlers: {shaftState: {postMessage: ask}}}});
    Object.defineProperty(window, 'shaftSaid', {value: said});
    window.alert = () => {};
    window.confirm = () => false;
    window.prompt = () => null;
})"""

# After it: wait until the page stops changing, then read it. Only what is on show counts. A checkbox is a list's when it
# is in a list or a table, or has others like it above or below: one alone, or some in a line, are the page's filters.
READ_JS = """(async () => {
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
        if (text && (row || stacked(around))) rows.push({text, done});
    }
    if (!rows.length) {                                     // a list whose finished items are struck through
        const all = [...document.querySelectorAll('li,[role=listitem]')].filter(e => shown(e) && words(e));
        const lists = new Set(all.filter(struck).map(e => e.parentElement));
        rows = all.filter(e => lists.has(e.parentElement)).map(e => ({text: words(e), done: struck(e)}));
    }

    const title = line(document.title).toLowerCase();
    const lines = text => text.split('\\n').map(line).filter(Boolean);
    const heading = document.querySelector('h1');
    const names = [title, heading ? line(heading.innerText).toLowerCase() : ''];
    const whole = document.body ? lines(document.body.innerText) : [];
    for (const c of document.querySelectorAll(CONTROLS + ',label:has(input)')) c.remove();
    const plain = document.body ? lines(document.body.innerText) : [];
    const text = (plain.length ? plain : whole).filter(l => !names.includes(l.toLowerCase()) && /[\\p{L}\\p{N}]/u.test(l))
        .reduce((a, b) => a ? a + (/[.!?:;,…]$/.test(a) ? ' ' : ' · ') + b : b, '');
    return JSON.stringify({published: window.shaftSaid.widget ?? null, text: cut(text, 300),
        items: rows.slice(0, 500).map(r => ({text: cut(r.text, 200), done: r.done}))});
})()"""


def read(document: str, state: str) -> dict:
    """{published: the JSON text the page gave SHAFT.widget or None, items: [{text, done}], text} for the assembled page
    with its saved `state` (JSON text). Raise NotDrawn."""
    ends = time.monotonic() + DEADLINE_S
    chromium = browser.headless()
    if chromium is None:
        raise NoBrowser("no shared Chromium")
    if not _turn.acquire(timeout=DEADLINE_S):
        raise Busy("other pages were being read")
    try:
        # The browser's last processes may still write as the folder goes
        with tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True) as tmp, \
                open(Path(tmp) / OWNER, "w") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX)
            return _read(Path(tmp).resolve(), chromium, document, state, ends)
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


def _read(folder: Path, chromium: Path, document: str, state: str, ends: float) -> dict:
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
    try:
        call = _Pipe(proc).call
        target = call("Target.createTarget", url="about:blank")["targetId"]
        session = call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        frame = call("Page.getFrameTree", session)["frameTree"]["frame"]["id"]
        _run(call, session, f"{HOST_JS}({json.dumps(state)})")
        call("Page.setDocumentContent", session, frameId=frame, html=document)
        found = json.loads(_run(call, session, READ_JS))
    except (OSError, ValueError, KeyError, TypeError) as e:
        late = time.monotonic() >= ends
        raise NotDrawn("the page took too long" if late else f"the browser answered {type(e).__name__}: {e}") from None
    finally:
        timer.cancel()
        stop()
        timer.join()            # before the process id is given back: it must not stop another
        proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            with contextlib.suppress(OSError):
                pipe.close()
    if isinstance(found, dict) and found.get("loading") is True:
        raise NotDrawn("the page was still loading")
    if not (isinstance(found, dict) and isinstance(found.get("items"), list) and isinstance(found.get("text"), str)
            and isinstance(found.get("published"), str | None)):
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
        return b"".join(parts) + end

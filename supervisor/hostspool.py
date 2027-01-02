"""A request spool between the supervisor and an app that does work only it can do on the operator's device.

The app links itself as a host (a 32-digit hexadecimal id), long-polls for work and answers it; the supervisor queues
requests and waits for their answers. Everything lives as small JSON files in one folder under SUP_DIR, guarded by an
exclusive lock, so the web process (where the app calls in) and a broker run (where an instance asks) share it.

Used by the browser tabs (tabs.py: the SHAFT extension's native host) and the screen (screen.py: the macOS app).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import select
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import core

LIVE_S = 40      # a host that has not called for this long is gone
KEEP_S = 120     # any spool file older than this is swept
ID = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)


class Refused(ValueError):
    """Invalid input or an operation that cannot be carried out."""


class Conflict(Refused):
    """An answer without a matching, outstanding request, or work asked for by a host that is not linked."""


class Spool:
    def __init__(self, folder: str, noun: str, gone: str):
        self.folder, self.noun, self.gone = folder, noun, gone

    @staticmethod
    def _open(path: Path, name: str, flags: int) -> int:
        try:
            return os.open(path / name, flags, 0o600)
        except FileNotFoundError:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            return os.open(path / name, flags, 0o600)

    @contextmanager
    def locked(self):
        path = core.SUP_DIR / self.folder
        with os.fdopen(self._open(path, ".lock", os.O_CREAT | os.O_RDWR), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield path

    @contextmanager
    def watch(self):
        """Yields wait(seconds), which returns when the folder has changed since the watch opened, whichever process
        changed it, or when the time is up. Every write here creates, renames or removes a file, so none is missed."""
        path = core.SUP_DIR / self.folder
        fd = self._open(path, "", os.O_RDONLY)
        try:
            with closing(select.kqueue()) as queue:
                # Arm before looking so changes between the look and the wait are queued.
                event = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                      fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME)
                queue.control([event], 0)

                def wait(seconds):
                    # The directory may have been replaced before the watch was armed.
                    try:
                        if not os.path.samestat(os.fstat(fd), path.stat()):
                            return
                    except FileNotFoundError:
                        return
                    queue.control(None, 1, seconds)

                yield wait
        finally:
            os.close(fd)

    @staticmethod
    def write(path: Path, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(data, stream)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    @staticmethod
    def read(path: Path) -> dict:
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return {}

    @staticmethod
    def sweep(path: Path, now: float) -> None:
        for pattern in ("*.json", ".tmp-*"):
            for file in path.glob(pattern):
                if now - file.stat().st_mtime >= KEEP_S:
                    file.unlink()

    @staticmethod
    def host_path(path: Path, host: str) -> Path:
        return path / f"host-{host}.json"

    def live_in(self, path: Path, now: float) -> dict:
        return {file.stem[5:]: row for file in sorted(path.glob("host-*.json"))
                if (row := self.read(file)) and now - row["seen"] < LIVE_S}

    def check_host(self, host: str) -> str:
        if not isinstance(host, str) or not ID.fullmatch(host):
            raise Refused(f"Use a 32-digit hexadecimal {self.noun} host ID.")
        return host.lower()

    def link(self, host: str, row: dict) -> None:
        host = self.check_host(host)
        with self.locked() as path:
            now = time.time()
            self.sweep(path, now)
            self.write(self.host_path(path, host), {**row, "seen": now})

    def live(self) -> dict:
        """The linked hosts that called recently, by id."""
        if not (core.SUP_DIR / self.folder).exists():   # nothing ever linked: no spool folder needed
            return {}
        with self.locked() as path:
            now = time.time()
            self.sweep(path, now)
            return self.live_in(path, now)

    def supersede(self, host: str) -> None:
        """No call of this host that waits now takes anything more (calls with `turn`)."""
        with self.locked() as path:
            if row := self.read(file := self.host_path(path, host)):
                self.write(file, {**row, "turn": ""})

    def work(self, host: str, wait: int, note: dict | None = None, *, on_linked=None, turn: str = "") -> dict | None:
        """The next request for this host, waiting up to `wait` seconds. `note` is stored on its row (what it says of
        itself on each call). `turn`: this call's own name. Only the host's latest call then takes a request: one it gave
        up still waits here, and would take it for nobody."""
        host = self.check_host(host)
        deadline = time.monotonic() + wait
        with self.locked() as path:
            now = time.time()
            self.sweep(path, now)
            file = self.host_path(path, host)
            row = self.read(file)
            if not row:   # swept while the Mac slept or the server was down: an empty answer would leave it unlinked for good
                raise Conflict(f"This {self.noun} is not linked. Send its link again.")
            self.write(file, {**row, **(note or {}), "seen": now} | ({"turn": turn} if turn else {}))
            if on_linked is not None:
                on_linked(host)
        while True:
            with self.watch() as changed:
                with self.locked() as path:
                    now = time.time()
                    if turn and self.read(self.host_path(path, host)).get("turn") != turn:
                        return None
                    for file in sorted(path.glob("request-*.json")):
                        row = self.read(file)
                        if row["host"] == host and now < row.get("take_by", row["expires"]):
                            request = row["request"]
                            file.rename(path / f"work-{request['id']}.json")
                            # It now works on this, and calls again only after.
                            if linked := self.read(self.host_path(path, host)):
                                self.write(self.host_path(path, host), {**linked, "seen": now})
                            return request
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                changed(left)

    def answer(self, host: str, id: str, payload: dict) -> None:
        if not all(isinstance(v, str) and ID.fullmatch(v) for v in (host, id)):
            raise Refused(f"Use 32-digit hexadecimal {self.noun} host and request IDs.")
        host, id = host.lower(), id.lower()
        with self.locked() as path:
            now = time.time()
            self.sweep(path, now)
            file, replied = path / f"work-{id}.json", path / f"answer-{id}.json"
            row = self.read(file)
            if not row or row["host"] != host or now >= row["expires"] or replied.exists():
                raise Conflict(f"This {self.noun} request is no longer waiting for an answer from this host.")
            self.write(replied, payload)
            file.unlink()

    def exchange(self, hosts: dict, op: str, args: dict, deadline: float, *, pickup: float | None = None) -> dict:
        """Ask each host at once and wait for every answer, a host gone quiet or the deadline. With `pickup`, a host has
        that many seconds to take its request: one it did not take is withdrawn ({"ok": False, "error": "not-taken"}), so
        it certainly did nothing, and one it took is waited for until the deadline however quiet the host is."""
        late = f"The {self.noun} did not answer in time."
        pending, results = {}, {}
        take_by = None if pickup is None else time.time() + pickup
        try:
            with self.locked() as path:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Refused(late)
                for host in hosts:
                    id = secrets.token_hex(16)
                    pending[host] = id
                    self.write(path / f"request-{id}.json",
                               {"host": host, "expires": time.time() + left, "request": {"id": id, "op": op, "args": args}}
                               | ({} if take_by is None else {"take_by": take_by}))
            waiting = dict(pending)
            while waiting:
                with self.watch() as changed:
                    gone_at = float("inf")
                    with self.locked() as path:
                        now = time.time()
                        for host, id in list(waiting.items()):
                            file = path / f"answer-{id}.json"
                            if row := self.read(file):
                                file.unlink()
                                results[host] = row
                            elif take_by is not None:
                                if not (request := path / f"request-{id}.json").exists():
                                    continue            # taken
                                if now < take_by:
                                    gone_at = min(gone_at, take_by)
                                    continue
                                request.unlink()
                                results[host] = {"ok": False, "error": "not-taken"}
                            else:
                                host_gone_at = self.read(self.host_path(path, host)).get("seen", 0) + LIVE_S
                                if now < host_gone_at:
                                    gone_at = min(gone_at, host_gone_at)
                                    continue
                                results[host] = {"ok": False, "message": self.gone}
                            del waiting[host]
                    left = deadline - time.monotonic()
                    if not waiting or left <= 0:
                        break
                    # A quiet host can expire without changing the directory.
                    changed(max(0, min(left, gone_at - time.time())))
        finally:
            with self.locked() as path:
                for host, id in pending.items():
                    # One accepted since the last look is an answer like the others.
                    if host not in results and (row := self.read(path / f"answer-{id}.json")):
                        results[host] = row
                    for state in ("request", "work", "answer"):
                        (path / f"{state}-{id}.json").unlink(missing_ok=True)
        return {host: results.get(host, {"ok": False, "message": late}) for host in hosts}

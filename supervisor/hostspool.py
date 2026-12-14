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
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import core

LIVE_S = 40      # a host that has not called for this long is gone
KEEP_S = 120     # any spool file older than this is swept
LOOK_S = 0.1
ID = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)


class Refused(ValueError):
    """Invalid input or an operation that cannot be carried out."""


class Conflict(Refused):
    """An answer without a matching, outstanding request, or work asked for by a host that is not linked."""


class Spool:
    def __init__(self, folder: str, noun: str, gone: str):
        self.folder, self.noun, self.gone = folder, noun, gone

    @contextmanager
    def locked(self):
        path = core.SUP_DIR / self.folder
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path / ".lock", os.O_CREAT | os.O_RDWR, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield path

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

    def work(self, host: str, wait: int, note: dict | None = None) -> dict | None:
        """The next request for this host, waiting up to `wait` seconds. `note` is stored on its row (what it says of
        itself on each call)."""
        host = self.check_host(host)
        deadline = time.monotonic() + wait
        with self.locked() as path:
            now = time.time()
            self.sweep(path, now)
            file = self.host_path(path, host)
            row = self.read(file)
            if not row:   # swept while the Mac slept or the server was down: an empty answer would leave it unlinked for good
                raise Conflict(f"This {self.noun} is not linked. Send its link again.")
            self.write(file, {**row, **(note or {}), "seen": now})
        while True:
            with self.locked() as path:
                now = time.time()
                for file in sorted(path.glob("request-*.json")):
                    row = self.read(file)
                    if row["host"] == host and now < row["expires"]:
                        request = row["request"]
                        file.rename(path / f"work-{request['id']}.json")
                        if linked := self.read(self.host_path(path, host)):   # it now works on this, and calls again only after
                            self.write(self.host_path(path, host), {**linked, "seen": now})
                        return request
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            time.sleep(min(LOOK_S, left))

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

    def exchange(self, hosts: dict, op: str, args: dict, deadline: float) -> dict:
        """Ask each host at once and wait for every answer, a host gone quiet or the deadline."""
        late = f"The {self.noun} did not answer in time."
        pending, results = {}, {}
        try:
            with self.locked() as path:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Refused(late)
                for host in hosts:
                    id = secrets.token_hex(16)
                    pending[host] = id
                    self.write(path / f"request-{id}.json",
                               {"host": host, "expires": time.time() + left, "request": {"id": id, "op": op, "args": args}})
            waiting = dict(pending)
            while waiting:
                with self.locked() as path:
                    now = time.time()
                    for host, id in list(waiting.items()):
                        file = path / f"answer-{id}.json"
                        if row := self.read(file):
                            file.unlink()
                            results[host] = row
                        elif now - self.read(self.host_path(path, host)).get("seen", 0) >= LIVE_S:
                            results[host] = {"ok": False, "message": self.gone}
                        else:
                            continue
                        del waiting[host]
                left = deadline - time.monotonic()
                if not waiting or left <= 0:
                    break
                time.sleep(min(LOOK_S, left))
            return {host: results.get(host, {"ok": False, "message": late}) for host in hosts}
        finally:
            with self.locked() as path:
                for id in pending.values():
                    for state in ("request", "work", "answer"):
                        (path / f"{state}-{id}.json").unlink(missing_ok=True)

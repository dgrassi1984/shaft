"""Validate marked PDF uploads and run the isolated PyMuPDF worker."""
from __future__ import annotations

import fcntl
import json
import re
import struct
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import core, messages, pyenv
from .remarkable import PYMUPDF_PACKAGE

WORKER = Path(__file__).with_name("pdfmarks_worker.py")
MAX_PAGES = 200
EDGE = 4096
TIMEOUT = 45


class BadMarks(ValueError):
    pass


class Unreadable(ValueError):
    pass


class TooLarge(ValueError):
    pass


class Unavailable(RuntimeError):
    pass


def pages(files: list[tuple[str, bytes]], count: int) -> dict[int, bytes]:
    if not 1 <= len(files) <= MAX_PAGES:
        raise BadMarks(f"Send from 1 to {MAX_PAGES} marked pages.")
    marks = {}
    for name, data in files:
        match = re.fullmatch(r"page-([1-9][0-9]{0,9})\.png", name)
        if not match:
            raise BadMarks("Name each PNG page-<number>.png, starting at page 1.")
        number = int(match[1])
        if number in marks or number > count:
            raise BadMarks(f"Page {number} is repeated or out of range.")
        if data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" or len(data) < 33:
            raise BadMarks(f"Page {number} needs a PNG image.")
        width, height = struct.unpack_from(">II", data, 16)
        if not (1 <= width <= EDGE and 1 <= height <= EDGE):
            raise BadMarks(f"Page {number} needs a PNG at most {EDGE} pixels on each edge.")
        marks[number] = data
    return marks


def _run(args: list[str], scratch: Path) -> int:
    return subprocess.run(args, cwd=scratch, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=TIMEOUT,
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(scratch),
                               "TMPDIR": str(scratch), "UV_CACHE_DIR": str(scratch / "uv-cache")}).returncode


def _setup(scratch: Path, *, install: bool = True) -> Path:
    home = core.SUP_DIR / "pdf"
    venv = home / "venv"
    python = venv / "bin" / "python"
    version = PYMUPDF_PACKAGE.split("==")[1]
    probe = [str(python), "-I", "-B", "-c", "import pymupdf; from importlib.metadata import version; "
             f"raise SystemExit(version('pymupdf') not in ({version!r}, {version + '.0'!r}))"]
    if not install:
        if python.exists() and not _run(probe, scratch):
            return python
        raise Unavailable("The PDF worker must already be installed for a replay.")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    with (home / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if python.exists() and not _run(probe, scratch):
            return python
        try:
            uv = pyenv.uv_binary()
        except RuntimeError as e:
            raise Unavailable(str(e)) from None
        if not python.exists() and _run([uv, "venv", "--clear", "--python", core.PYTHON, str(venv)], scratch):
            raise Unavailable("uv could not create the PDF worker environment on the SHAFT server.")
        if _run([uv, "pip", "install", "--python", str(python), PYMUPDF_PACKAGE], scratch) or _run(probe, scratch):
            raise Unavailable(f"uv could not install or load {PYMUPDF_PACKAGE} on the SHAFT server.")
        return python


@contextmanager
def _worker(original: bytes, mode: str, marks: dict[int, bytes], *, install: bool = True):
    with tempfile.TemporaryDirectory(prefix="shaft-pdf-") as tmp:
        scratch = Path(tmp)
        try:
            python = _setup(scratch, install=install)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Unavailable(f"The SHAFT server could not set up its PDF worker: {e}.") from None
        (scratch / "original.pdf").write_bytes(original)
        for number, png in marks.items():
            (scratch / f"mark-{number}.png").write_bytes(png)
        try:
            limit = MAX_PAGES if mode == "check" else messages.ATTACH_MAX_BYTES
            if _run([str(python), "-I", "-B", str(WORKER), mode, str(limit)], scratch):
                raise Unavailable("The PDF worker could not start or stopped unexpectedly on the SHAFT server.")
        except subprocess.TimeoutExpired:
            raise Unavailable(f"The PDF worker took longer than {TIMEOUT} seconds.") from None
        except OSError:
            raise Unavailable("The SHAFT server could not start its PDF worker.") from None
        try:
            with (scratch / "result.json").open() as result:
                answer = json.loads(result.read(1024))
        except (OSError, ValueError):
            raise Unavailable("The PDF worker did not report a result.") from None
        if error := {"bad_marks": BadMarks, "unreadable": Unreadable, "too_large": TooLarge}.get(answer["status"]):
            raise error(answer["message"])
        yield scratch, answer


def check(original: bytes, *, replay: bool = False) -> int:
    """Return the number of pages of a PDF that can be opened for marking."""
    with _worker(original, "check", {}, install=not replay) as (_, answer):
        return answer["page_count"]


@contextmanager
def compose(original: bytes, count: int, marks: dict[int, bytes]):
    """Yield the marked PDF, temporary picture paths, and its save mode."""
    with _worker(original, str(count), marks) as (scratch, answer):
        path = scratch / "marked.pdf"
        pictures = [(p, scratch / f"page-{p:03d}.png") for p in sorted(marks)]
        if path.stat().st_size > messages.ATTACH_MAX_BYTES:
            raise TooLarge(f"The marked PDF is larger than {messages.size_text(messages.ATTACH_MAX_BYTES)}.")
        yield path.read_bytes(), pictures, answer["status"]

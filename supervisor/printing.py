"""The operator's printers on the server Mac, through CUPS (`/usr/bin/lpstat` and `/usr/bin/lp`). Stdlib only.

An instance never reaches CUPS itself: its sandbox has no printers. The broker lists granted printers and submits a
print job for it only to printers the operator allowed for that instance (`shaft printing <n> allow <printer>`,
core.printer_grants).

  present()           whether lpstat and lp are executable on this computer.
  printers()          [{name, default, state, description?}] parsed from `lpstat -l -p` and `lpstat -d`.
  print_file(...)     submit one file to CUPS and return its job id, or raise PrintError in words.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

LPSTAT = "/usr/bin/lpstat"
LP = "/usr/bin/lp"
LIST_TIMEOUT_S = 20
PRINT_TIMEOUT_S = 30
MAX_COPIES = 10

ALLOWED_SUFFIXES = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".heic", ".txt", ".md"})
TEXT_SUFFIXES = frozenset({".txt", ".md"})

PAGES_RE = re.compile(r"^[1-9]\d*(?:-[1-9]\d*)?(?:,[1-9]\d*(?:-[1-9]\d*)?)*$")
_PRINTER_RE = re.compile(r"^printer\s+(\S+)\s+(.*)$")
_DEFAULT_RE = re.compile(r"^system default destination:\s*(\S+)", re.MULTILINE)
_JOB_ID_RE = re.compile(r"request id is (\S+)")


class PrintError(RuntimeError):
    """Printers could not be listed or a file could not be printed: the message says why, in words."""


def present() -> bool:
    return os.access(LPSTAT, os.X_OK) and os.access(LP, os.X_OK)


def _env() -> dict[str, str]:
    """Only what CUPS needs: the supervisor's environment is never handed to lpstat or lp; English status messages."""
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "USER", "LOGNAME", "PATH", "LANG", "TMPDIR")}
    env["LC_MESSAGES"] = "C"
    return env


def check_suffix(path: Path) -> str:
    """The lowercased suffix when this file type may be printed, else PrintError telling the instance to make a PDF."""
    suffix = Path(path).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        what = suffix or "files without an extension"
        raise PrintError(f"cannot print {what}: make a PDF first (allowed: PDF, PNG, JPEG, GIF, TIFF, HEIC, TXT, MD)")
    return suffix


def validate_copies(copies: int) -> int:
    if isinstance(copies, bool) or not isinstance(copies, int) or not (1 <= copies <= MAX_COPIES):
        raise PrintError(f"copies must be a whole number from 1 to {MAX_COPIES}")
    return copies


def validate_pages(pages: str | None) -> str | None:
    """Validate a CUPS page-range specification like '1-3,5', or None when empty."""
    if pages is None:
        return None
    if not isinstance(pages, str):
        raise PrintError("pages must be a string like '1-3,5'")
    cleaned = pages.strip()
    if not cleaned:
        return None
    if not PAGES_RE.fullmatch(cleaned):
        raise PrintError(f"invalid page range {cleaned!r}: use numbers and ranges like '1-3,5'")
    for part in cleaned.split(","):
        if "-" in part:
            start, end = (int(x) for x in part.split("-", 1))
            if start > end:
                raise PrintError(f"invalid page range {cleaned!r}: start page {start} is after end page {end}")
    return cleaned


def parse_default(text: str) -> str | None:
    """`lpstat -d` -> the default printer's name, or None when no default is set."""
    m = _DEFAULT_RE.search(text or "")
    return m.group(1) if m else None


def _printer_state(rest: str) -> str:
    rest = rest.strip()
    if rest.startswith("is idle"):
        return "idle"
    if rest.startswith("now printing"):
        return "printing"
    if rest.startswith("disabled"):
        return "disabled"
    if rest.startswith("is "):
        word = rest[3:].split(".", 1)[0].split()
        return word[0].lower() if word else "unknown"
    words = rest.split()
    return words[0].rstrip(".").lower() if words else "unknown"


def parse_printers(text: str, default: str | None = None) -> list[dict]:
    """`lpstat -p` (or `lpstat -l -p`) -> [{name, default, state, description?}]."""
    rows: list[dict] = []
    for line in (text or "").splitlines():
        if not line:
            continue
        if line[0] in (" ", "\t"):
            if rows:
                stripped = line.strip()
                if stripped.startswith("Description:"):
                    desc = stripped.partition(":")[2].strip()
                    if desc:
                        rows[-1]["description"] = desc
            continue
        if (m := _PRINTER_RE.match(line)):
            name, rest = m.group(1), m.group(2)
            rows.append({"name": name, "default": name == default, "state": _printer_state(rest)})
    return rows


def parse_job_id(text: str) -> str:
    """`lp` stdout ('request id is X-123 (1 file(s))') -> 'X-123'."""
    m = _JOB_ID_RE.search(text or "")
    if m:
        return m.group(1)
    cleaned = " ".join((text or "").split())
    return cleaned[:80] if cleaned else "unknown"


def _no_destinations(r: subprocess.CompletedProcess) -> bool:
    combined = f"{r.stdout or ''}\n{r.stderr or ''}".lower()
    return "no destinations added" in combined


def printers() -> list[dict]:
    """Every printer configured in CUPS on this Mac, with default flag, state, and optional description."""
    if not present():
        raise PrintError("CUPS printing (lpstat/lp) is not on this computer")
    env = _env()
    try:
        rp = subprocess.run([LPSTAT, "-l", "-p"], capture_output=True, text=True, timeout=LIST_TIMEOUT_S,
                            env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise PrintError(f"listing printers took more than {LIST_TIMEOUT_S} s") from None
    except OSError as e:
        raise PrintError(f"could not run lpstat: {e}") from None
    if rp.returncode != 0:
        if _no_destinations(rp):
            return []
        detail = (rp.stderr or rp.stdout or "").strip()[:300] or f"exit {rp.returncode}"
        raise PrintError(f"lpstat failed: {detail}")
    try:
        rd = subprocess.run([LPSTAT, "-d"], capture_output=True, text=True, timeout=LIST_TIMEOUT_S,
                            env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise PrintError(f"reading the default printer took more than {LIST_TIMEOUT_S} s") from None
    except OSError as e:
        raise PrintError(f"could not run lpstat: {e}") from None
    default = parse_default(rd.stdout) if rd.returncode == 0 else None
    return parse_printers(rp.stdout, default=default)


def print_file(path: Path, printer: str | None = None, copies: int = 1, pages: str | None = None,
               two_sided: bool = False, title: str = "") -> str:
    """Submit `path` to CUPS through `/usr/bin/lp` and return the job id (e.g. 'Brother_HL-42')."""
    if not present():
        raise PrintError("CUPS printing (lpstat/lp) is not on this computer")
    path = Path(path)
    suffix = check_suffix(path)
    copies = validate_copies(copies)
    validated_pages = validate_pages(pages)
    if not isinstance(two_sided, bool):
        raise PrintError("two_sided must be true or false")
    clean_printer = None
    if printer is not None:
        if not isinstance(printer, str):
            raise PrintError("printer must be a printer name")
        stripped = printer.strip()
        if stripped:
            if stripped.startswith("-") or any(c.isspace() or ord(c) < 32 for c in stripped):
                raise PrintError(f"invalid printer name {stripped!r}")
            clean_printer = stripped
    clean_title = " ".join(str(title or "").split())[:120] or path.name

    args = [LP]
    if clean_printer:
        args += ["-d", clean_printer]
    args += ["-n", str(copies)]
    if validated_pages:
        args += ["-P", validated_pages]
    if two_sided:
        args += ["-o", "sides=two-sided-long-edge"]
    if suffix in TEXT_SUFFIXES:
        args += ["-o", "document-format=text/plain"]
    args += ["-t", clean_title, "--", str(path)]

    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=PRINT_TIMEOUT_S,
                           env=_env(), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise PrintError(f"printing took more than {PRINT_TIMEOUT_S} s") from None
    except OSError as e:
        raise PrintError(f"could not run lp: {e}") from None
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[:300] or f"exit {r.returncode}"
        raise PrintError(f"lp failed: {detail}")
    return parse_job_id(r.stdout)

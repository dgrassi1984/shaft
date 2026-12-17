"""The operator's reMarkable tablet, through reMarkable's own cloud: send a document to its home, read annotations back.

reMarkable has no public cloud API. SHAFT drives it with ddvk/rmapi (the maintained fork of the reverse-engineered
client), a pinned release checked against its SHA-256, and reads what the tablet wrote with rmscene and PyMuPDF in
SHAFT's own environment for it. Everything lives in `.supervisor/remarkable/`:

  bin/rmapi        the client (RMAPI_VERSION), installed by setup()
  venv/            Python with rmscene and PyMuPDF, for remarkable_worker.py
  rmapi.conf       the device and user tokens of the pairing (0600). An instance never sees it: the broker runs the
                   client for it, and only on the operator's switch for that instance (core.remarkable_enabled).

The operator pairs once (pair(code)) with an 8-letter code from CONNECT_URL; the free cloud is enough (without
Connect a document not opened for 50 days stops syncing, which a printout never reaches).

  status()                       {installed, paired, problem, connect_url}
  setup()                        install or update the client and the environment; lines of what was done
  pair(code) / unpair()          make or forget the pairing
  send(data, suffix, title)      upload a PDF or EPUB into the tablet's home ("My files") through the cloud's own
                                 upload endpoint; {id, name}
  documents(limit)               the documents in the cloud, newest first
  read(document, out_dir)        download one and write notes, page pictures and annotated.pdf; the worker's answer
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from . import core

RMAPI_VERSION = "v0.0.35"
RMAPI_ASSETS = {   # the release's own digests (GitHub), checked again on every install
    "arm64": ("rmapi-macos-arm64.zip", "fb55b6c782b83dc0ccbb236359d738727c4c600378feae920fcab505862f624a"),
    "x86_64": ("rmapi-macos-intel.zip", "1afc2c4d73ddde60e22e0ff8d2bc737450dfcaeaa723eb6a3b863ac96cb2102c"),
}
RMAPI_URL = "https://github.com/ddvk/rmapi/releases/download/{version}/{asset}"
PACKAGES = ("rmscene==0.8.0", "pymupdf==2.2")
CONNECT_URL = "https://my.remarkable.com/device/desktop/connect"
CODE_RE = re.compile(r"^[a-z]{8}$")
SUFFIXES = frozenset({".pdf", ".epub"})
MAX_BYTES = 100_000_000          # the cloud's own web upload cap
NAME_CHARS = 120
CALL_TIMEOUT_S = 120
PAIR_TIMEOUT_S = 60
WORKER_TIMEOUT_S = 300
WORKER = Path(__file__).with_name("remarkable_worker.py")

NOT_SET_UP = "the reMarkable is not set up on the SHAFT server: pair it in the SHAFT app (Settings → reMarkable) or run `shaft remarkable pair` there"


class RemarkableError(RuntimeError):
    """The cloud or the client said no, or nothing is set up: the message says why, in words."""


def home() -> Path:
    return core.SUP_DIR / "remarkable"


def rmapi() -> Path:
    return home() / "bin" / "rmapi"


def python() -> Path:
    return home() / "venv" / "bin" / "python"


def config() -> Path:
    return home() / "rmapi.conf"


def installed() -> bool:
    return os.access(rmapi(), os.X_OK) and python().exists()


def paired() -> bool:
    try:
        text = config().read_text()
    except OSError:
        return False
    return bool(re.search(r"(?im)^devicetoken:[ \t]*\S", text))


def status() -> dict:
    problem = None if installed() and paired() else NOT_SET_UP
    return {"installed": installed(), "paired": paired(), "problem": problem, "connect_url": CONNECT_URL,
            "client": RMAPI_VERSION}


# -- setup ------------------------------------------------------------------------------------------------------------
def _installed_version() -> str | None:
    try:
        return (home() / "bin" / "VERSION").read_text().strip() or None
    except OSError:
        return None


def _install_rmapi() -> str:
    machine = platform.machine()
    if platform.system() != "Darwin" or machine not in RMAPI_ASSETS:
        raise RemarkableError(f"the reMarkable client is installed only on a Mac (this is {platform.system()} "
                              f"{machine})")
    asset, digest = RMAPI_ASSETS[machine]
    url = RMAPI_URL.format(version=RMAPI_VERSION, asset=asset)
    bindir = rmapi().parent
    bindir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home()) as tmp:
        archive = Path(tmp) / asset
        try:   # curl: the system's certificates, whatever Python SHAFT runs on
            subprocess.run(["/usr/bin/curl", "-fsSL", "--max-time", "300", "-o", str(archive), url],
                           check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            raise RemarkableError(f"could not download {url}: {e.stderr.strip() or e.returncode}") from None
        got = hashlib.sha256(archive.read_bytes()).hexdigest()
        if got != digest:
            raise RemarkableError(f"{asset} has SHA-256 {got}, not the pinned {digest}: not installed")
        with zipfile.ZipFile(archive) as z:
            if "rmapi" not in z.namelist():
                raise RemarkableError(f"{asset} holds no rmapi binary")
            staged = bindir / f".rmapi-{os.getpid()}"
            staged.write_bytes(z.read("rmapi"))
        staged.chmod(0o755)
        os.replace(staged, rmapi())
    (bindir / "VERSION").write_text(RMAPI_VERSION + "\n")
    return f"client: ddvk/rmapi {RMAPI_VERSION} ({asset}, SHA-256 checked)"


def setup() -> list[str]:
    """Install or update the client and the reading environment; every step can be repeated (a current install does
    nothing). Raises RemarkableError, or RuntimeError when uv is missing."""
    from . import pyenv
    home().mkdir(parents=True, exist_ok=True)
    home().chmod(0o700)
    done = []
    if not os.access(rmapi(), os.X_OK) or _installed_version() != RMAPI_VERSION:
        done.append(_install_rmapi())
    uv = pyenv.uv_binary()
    try:
        if not python().exists():
            subprocess.run([uv, "venv", "--clear", "--python", core.PYTHON, str(python().parent.parent)],
                           check=True, capture_output=True, text=True)
            done.append(f"made {python().parent.parent}")
        probe = subprocess.run([str(python()), "-I", "-c", "import rmscene, pymupdf"], capture_output=True)
        if probe.returncode != 0:
            subprocess.run([uv, "pip", "install", "--python", str(python()), *PACKAGES], check=True,
                           capture_output=True, text=True)
            done.append("reading: " + ", ".join(PACKAGES))
    except subprocess.CalledProcessError as e:
        raise RemarkableError(f"{' '.join(e.cmd[:3])} … failed: {(e.stderr or '').strip()[-400:] or e.returncode}") \
            from None
    return done


# -- the client -------------------------------------------------------------------------------------------------------
def _env(scratch: str) -> dict[str, str]:
    """Only what the client needs: the token file, a scratch HOME, no SHAFT secrets."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TMPDIR", "USER", "LOGNAME")}
    env.update({"RMAPI_CONFIG": str(config()), "HOME": scratch, "LC_ALL": "C"})
    return env


def _said(proc: subprocess.CompletedProcess) -> str:
    text = " ".join(((proc.stderr or "") + " " + (proc.stdout or "")).split())
    text = re.sub(r"Enter one-time code \(go to \S+\):?", "", text)                 # the client's own prompt
    text = re.sub(r"(?:ERROR: )?\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \S+\.go:\d+: ", "", text).strip()   # its log prefix
    return text[-400:] or f"exit {proc.returncode}"


def _call(args: list[str], cwd: str | None = None, timeout: int = CALL_TIMEOUT_S) -> str:
    """Run the client non-interactively (-ni: it never waits for a code) and return its output, or raise in words."""
    if not installed() or not paired():
        raise RemarkableError(NOT_SET_UP)
    with tempfile.TemporaryDirectory(prefix="rmapi-") as scratch:
        try:
            proc = subprocess.run([str(rmapi()), "-ni", *args], cwd=cwd or scratch, env=_env(scratch),
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RemarkableError(f"the reMarkable cloud did not answer within {timeout} s") from None
    if proc.returncode != 0:
        said = _said(proc)
        if "missing token" in said or "Unauthorized" in said or "401" in said:
            raise RemarkableError("the reMarkable pairing is no longer accepted: pair again in the SHAFT app "
                                  f"(Settings → reMarkable) ({said[-160:]})")
        raise RemarkableError(f"the reMarkable cloud refused: {said}")
    return proc.stdout


def pair(code: str) -> list[str]:
    """Pair with an 8-letter one-time code from CONNECT_URL (installing first when needed); the code reaches the
    client on its stdin, never on a command line. A refused code leaves the pairing as it was (a working one stays)."""
    code = (code or "").strip().lower()
    if not CODE_RE.fullmatch(code):
        raise RemarkableError(f"the code is the 8 letters shown at {CONNECT_URL}")
    done = setup()
    kept = config().read_bytes() if paired() else None   # a working pairing outlives a refused code

    def put_back() -> None:
        if kept is None:
            config().unlink(missing_ok=True)
        else:
            config().write_bytes(kept)
            config().chmod(0o600)
    config().unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="rmapi-") as scratch:
        try:   # ls: register the device with the code, take a user token, then list the root
            proc = subprocess.run([str(rmapi()), "ls"], cwd=scratch, env=_env(scratch), input=code + "\n",
                                  capture_output=True, text=True, timeout=PAIR_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            put_back()   # the client asks again on a refused code: never left waiting
            raise RemarkableError(f"the code was not accepted within {PAIR_TIMEOUT_S} s: make a new one at "
                                  f"{CONNECT_URL} and try again") from None
        except OSError as e:   # the client could not start: the pairing stays as it was
            put_back()
            raise RemarkableError(f"the reMarkable client could not start ({e}): run `shaft remarkable setup`") \
                from None
    if proc.returncode != 0 or not paired():
        put_back()
        raise RemarkableError(f"the reMarkable cloud did not accept the code ({_said(proc)[-200:]}): codes work once "
                              f"and expire; make a new one at {CONNECT_URL}")
    config().chmod(0o600)
    return [*done, "paired with the reMarkable cloud"]


def unpair() -> bool:
    """Forget the pairing; True when there was one. (The paired client stays listed in the account's devices until
    the operator removes it at my.remarkable.com.)"""
    there = config().exists()
    config().unlink(missing_ok=True)
    return there


def _nodes(path: str = "/") -> list[dict]:
    out = _call(["-json", "find", path])   # -json is the client's own flag, before the command
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        raise RemarkableError(f"the client answered something other than JSON: {out[:200]!r}") from None
    if not isinstance(rows, list):   # never read as "no documents"
        raise RemarkableError(f"the client answered {type(rows).__name__}, not a list of documents: {out[:200]!r}")
    return [r for r in rows if isinstance(r, dict)]


def documents(limit: int = 50) -> list[dict]:
    """[{id, name, modified, page, folder}] of the cloud's documents, newest first (trash left out)."""
    nodes = _nodes("/")
    by_id = {n.get("id"): n for n in nodes}
    rows = []
    for n in nodes:
        if n.get("type") != "DocumentType" or n.get("parent") == "trash":
            continue
        folder, parent, hops = [], n.get("parent") or "", 0
        while parent and parent in by_id and hops < 20:
            folder.insert(0, by_id[parent].get("name") or "?")
            parent, hops = by_id[parent].get("parent") or "", hops + 1
        rows.append({"id": n.get("id") or "", "name": n.get("name") or "", "modified": n.get("modifiedClient") or "",
                     "page": n.get("currentPage"), "folder": "/".join(folder)})
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows[:limit]


def clean_name(title: str) -> str:
    """A document name the tablet shows: one line, no slashes, at most NAME_CHARS characters."""
    name = " ".join(str(title or "").replace("/", "-").replace("\\", "-").split())
    name = "".join(c for c in name if c.isprintable())[:NAME_CHARS].strip(" .")
    if not name:
        raise RemarkableError("the document needs a name")
    return name


def check_file(data: bytes, suffix: str) -> str:
    """The lowercased suffix of a file the tablet takes, or RemarkableError saying why not."""
    suffix = suffix.lower()
    if suffix not in SUFFIXES:
        raise RemarkableError(f"the reMarkable takes PDF and EPUB: make a PDF first (not {suffix or 'this file'})")
    if len(data) > MAX_BYTES:
        raise RemarkableError(f"the file is over {MAX_BYTES // 1_000_000} MB, the cloud's upload limit")
    if suffix == ".pdf" and not data.startswith(b"%PDF"):
        raise RemarkableError("the file is not a PDF (it does not start with %PDF)")
    if suffix == ".epub" and not data.startswith(b"PK"):
        raise RemarkableError("the file is not an EPUB (not a zip archive)")
    return suffix


AUTH_HOST = "https://webapp-prod.cloud.remarkable.engineering"
UPLOAD_URL = "https://internal.cloud.remarkable.com/doc/v2/files"
MIME = {".pdf": "application/pdf", ".epub": "application/epub+zip"}
LISTED_WAITS_S = (0, 2, 4)


def _curl(url: str, headers: dict[str, str], body: Path | None = None, timeout: int = CALL_TIMEOUT_S) -> tuple[int, str]:
    """(HTTP status, body) of one POST with curl (the system's certificates). The headers, which carry a token, go in
    a 0600 file beside the pairing, never on a command line."""
    with tempfile.TemporaryDirectory(dir=home(), prefix=".curl-") as tmp:
        hdr = Path(tmp) / "headers"
        fd = os.open(hdr, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{k}: {v}\n" for k, v in headers.items()))
        # -q first: never the account's .curlrc, which could trace the headers
        args = ["/usr/bin/curl", "-q", "-sS", "--max-time", str(timeout), "-X", "POST", "-H", f"@{hdr}",
                *(["--data-binary", f"@{body}"] if body else ["-H", "Content-Length: 0"]), url,
                "-w", "\n%{http_code}"]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 10,
                                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        except subprocess.TimeoutExpired:
            raise RemarkableError(f"the reMarkable cloud did not answer within {timeout} s") from None
    text, _, code = proc.stdout.rpartition("\n")
    if proc.returncode != 0 or not code.isdigit():
        raise RemarkableError(f"could not reach the reMarkable cloud (curl exit {proc.returncode}: "
                              f"{_plain(proc.stderr)})")
    return int(code), text


def _plain(text: str | None) -> str:
    """A cloud or curl message fit to show: one line, short, anything token-like (long runs of token characters) cut
    out, so a body or a diagnostic that echoes a bearer never reaches an instance."""
    return re.sub(r"[A-Za-z0-9._~+/=-]{32,}", "…", " ".join((text or "").split()))[:160]


def _user_token() -> str:
    """A fresh user token from the pairing's device token (the cloud's short-lived bearer)."""
    try:
        conf = config().read_text()
    except OSError:
        raise RemarkableError(NOT_SET_UP) from None
    device = re.search(r"(?im)^devicetoken:[ \t]*(\S+)", conf)
    if not device:
        raise RemarkableError(NOT_SET_UP)
    code, body = _curl(f"{AUTH_HOST}/token/json/2/user/new", {"Authorization": f"Bearer {device.group(1)}"})
    if code in (401, 403):
        raise RemarkableError("the reMarkable pairing is no longer accepted: pair again in the SHAFT app "
                              "(Settings → reMarkable)")
    if code != 200 or not body.strip():
        raise RemarkableError(f"the reMarkable cloud refused a user token (HTTP {code})")
    return body.strip()


def _upload(data: bytes, suffix: str, name: str) -> str:
    """Upload through the cloud's own simple endpoint, the one reMarkable's web app and browser extension use: the
    cloud makes the document itself (content, page data), in the format the current tablets and apps open. (The
    client's own `put` writes an older document format the current apps fail to load.) Returns the new id."""
    meta = base64.b64encode(json.dumps({"file_name": name}).encode("utf-8")).decode("ascii")
    with tempfile.TemporaryDirectory(dir=home(), prefix=".upload-") as tmp:
        body = Path(tmp) / f"document{suffix}"
        body.write_bytes(data)
        code, text = _curl(UPLOAD_URL, {"Authorization": f"Bearer {_user_token()}", "rm-meta": meta,
                                        "rm-source": "RoR-Browser", "Content-Type": MIME[suffix]}, body)
    try:
        answer = json.loads(text)
    except json.JSONDecodeError:
        answer = None
    if code not in (200, 201) or not isinstance(answer, dict) or not answer.get("docID"):
        raise RemarkableError(f"the reMarkable cloud refused the upload (HTTP {code}): {_plain(text)}")
    return str(answer["docID"])


def send(data: bytes, suffix: str, title: str) -> dict:
    """Upload one PDF or EPUB into the home ("My files"). A name already there gets " (2)", " (3)"…: nothing on the
    tablet is ever replaced. Returns {id, name}."""
    suffix = check_file(data, suffix)
    name = clean_name(title)
    taken = {n.get("name") for n in _nodes("/") if (n.get("parent") or "") == ""}
    base, k = name, 2
    while name in taken:
        name, k = f"{base} ({k})", k + 1
    doc_id = _upload(data, suffix, name)   # never repeated: a second POST would make a second document
    for wait in LISTED_WAITS_S:   # the listing can lag the upload by a moment
        hit = next((n for n in _nodes("/") if n.get("id") == doc_id and n.get("type") == "DocumentType"), None)
        if hit is not None:
            return {"id": doc_id, "name": hit.get("name") or name, "listed": True}
        time.sleep(wait)
    return {"id": doc_id, "name": name, "listed": False}   # accepted by the cloud, not listed yet: said so


def find(document: str, docs: list[dict] | None = None) -> dict:
    """One document by its id, or by its name (exact first, then the only one whose name contains it), among docs
    (documents(), newest first) or the cloud's now."""
    wanted = (document or "").strip()
    if not wanted:
        raise RemarkableError("document is required: an id or a name from remarkable_list")
    docs = documents(limit=10_000) if docs is None else docs
    for d in docs:
        if d["id"] == wanted:
            return d
    exact = [d for d in docs if d["name"] == wanted]
    if exact:
        return exact[0]   # newest first
    near = [d for d in docs if wanted.lower() in d["name"].lower()]
    if len(near) == 1:
        return near[0]
    if near:
        raise RemarkableError(f"{len(near)} documents match {wanted!r}: " + "; ".join(
            f"{d['name']} ({d['id']})" for d in near[:8]) + ": name one by its id")
    raise RemarkableError(f"no document {wanted!r} on the reMarkable")


def download(doc_id: str, dest: Path) -> Path:
    """The document's archive (.rmdoc: its PDF, page files and metadata) saved into dest."""
    dest.mkdir(parents=True, exist_ok=True)
    before = set(dest.iterdir())
    _call(["get", "--id", doc_id], cwd=str(dest))
    made = [p for p in dest.iterdir() if p not in before and p.is_file()]
    if len(made) != 1:
        raise RemarkableError(f"the download of {doc_id} left {len(made)} files, expected one archive")
    return made[0]


def render(archive: Path, out_dir: Path) -> dict:
    """The worker's answer for one downloaded archive (remarkable_worker.py, in SHAFT's reading environment)."""
    if not python().exists():
        raise RemarkableError(NOT_SET_UP)
    try:
        proc = subprocess.run([str(python()), "-I", str(WORKER), str(archive), str(out_dir)], capture_output=True,
                              text=True, timeout=WORKER_TIMEOUT_S, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    except subprocess.TimeoutExpired:
        raise RemarkableError(f"reading the annotations took over {WORKER_TIMEOUT_S} s") from None
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    try:
        answer = json.loads(lines[-1]) if lines else {}
    except json.JSONDecodeError:
        answer = {}
    if not answer.get("ok"):
        raise RemarkableError("could not read the annotations: " + (answer.get("error") or _said(proc)))
    return answer


def archive_bytes(doc_id: str) -> bytes:
    """The document's archive (.rmdoc) as bytes."""
    with tempfile.TemporaryDirectory(prefix="rmread-") as tmp:
        return download(doc_id, Path(tmp)).read_bytes()


def render_bytes(data: bytes, out_dir: Path) -> dict:
    """render() for an archive held as bytes."""
    with tempfile.TemporaryDirectory(prefix="rmread-") as tmp:
        archive = Path(tmp) / "document.rmdoc"
        archive.write_bytes(data)
        return render(archive, out_dir)


def notes_markdown(doc: dict, answer: dict, folder: str) -> str:
    """notes.md: what the operator wrote and marked, page by page, with the pictures to look at for the handwriting."""
    lines = [f"# {doc['name']}", "", f"reMarkable document {doc['id']}, changed {doc['modified'] or 'at an unknown time'}"
             f"; {answer.get('pages', 0)} pages ({answer.get('kind')}).", ""]
    rows = answer.get("annotated") or []
    if not rows:
        lines.append("Nothing written, typed or highlighted on it yet.")
    for row in rows:
        lines.append(f"## Page {row['page']}")
        if row.get("highlights"):
            lines.append("Highlighted:")
            lines += [f"- “{h}”" for h in row["highlights"]]
        if row.get("text"):
            lines += ["Typed on the tablet:", "", *[f"> {t}" if t else ">" for t in row["text"].splitlines()]]
        if row.get("image"):
            lines.append(f"Handwriting and pen marks ({row['strokes']} strokes): {folder}/{row['image']}")
        lines.append("")
    if answer.get("pdf"):
        lines.append(f"The whole document with the annotations drawn on it: {folder}/{answer['pdf']}")
    return "\n".join(lines).rstrip() + "\n"


def remove_install() -> None:
    """Everything in .supervisor/remarkable (`shaft remarkable off --forget`): the client, the environment, the
    pairing."""
    shutil.rmtree(home(), ignore_errors=True)

"""The operator's reMarkable tablet, through reMarkable's own cloud: send a document to its home, read annotations back.

reMarkable has no public cloud API. SHAFT drives it with ddvk/rmapi (the maintained fork of the reverse-engineered
client), a pinned release checked against its SHA-256, and reads what the tablet wrote with rmscene and PyMuPDF in
SHAFT's own environment for it. Everything lives in `.supervisor/remarkable/`:

  bin/rmapi        the client (RMAPI_VERSION), installed by setup()
  venv/            Python with rmscene and PyMuPDF, for remarkable_worker.py
  rmapi.conf       the device and user tokens of the pairing (0600). An instance never sees it: the broker runs the
                   client for it, and only on the operator's switch for that instance (core.remarkable_enabled).
  tree.cache       the client's cache of the document list (0600), dropped when the pairing changes

The operator pairs once (pair(code)) with an 8-letter code from CONNECT_URL; the free cloud is enough (without
Connect a document not opened for 50 days stops syncing, which a printout never reaches).

  status()                       {installed, paired, problem, connect_url}
  setup()                        install or update the client and the environment; lines of what was done
  pair(code) / unpair()          make or forget the pairing
  send(data, suffix, title, …)   upload a PDF or EPUB into the tablet's home ("My files") through the cloud's own
                                 upload endpoint; {id, name}
  documents(limit)               the documents in the cloud, newest first
  move(ids, folder, name)        move documents and folders, or rename one (remarkable_sync.py)
  trash(ids)                     move them to the tablet's trash, where the operator can restore them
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
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from . import core, remarkable_sync
from .remarkable_sync import TRASH

RMAPI_VERSION = "v0.0.35"
RMAPI_ASSETS = {   # the release's own digests (GitHub), checked again on every install
    "arm64": ("rmapi-macos-arm64.zip", "fb55b6c782b83dc0ccbb236359d738727c4c600378feae920fcab505862f624a"),
    "x86_64": ("rmapi-macos-intel.zip", "1afc2c4d73ddde60e22e0ff8d2bc737450dfcaeaa723eb6a3b863ac96cb2102c"),
}
RMAPI_URL = "https://github.com/ddvk/rmapi/releases/download/{version}/{asset}"
PYMUPDF_PACKAGE = "pymupdf==2.2"
PACKAGES = ("rmscene==0.8.0", PYMUPDF_PACKAGE)
CONNECT_URL = "https://my.remarkable.com/device/desktop/connect"
CODE_RE = re.compile(r"^[a-z]{8}$")
ID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SUFFIXES = frozenset({".pdf", ".epub"})
MAX_BYTES = 100_000_000          # the cloud's own web upload cap
NAME_CHARS = 120
CALL_TIMEOUT_S = 120
# A listing without the cache makes hundreds of requests, and now and then the cloud never answers one of them: start
# over soon. The last try is long for a large library on a slow link. Together they stay under the 120 s that an
# instance's call and a scheduled job get.
LIST_ATTEMPTS_S = (20, 20, 65)
PAIR_TIMEOUT_S = 60
WORKER_TIMEOUT_S = 300
WORKER = Path(__file__).with_name("remarkable_worker.py")
CLIENT_TREE_CACHE = Path("Library/Caches/rmapi/tree.cache")

NOT_SET_UP = "the reMarkable is not set up on the SHAFT server: pair it in the SHAFT app (Settings → reMarkable) or run `shaft remarkable pair` there"


class RemarkableError(RuntimeError):
    """The cloud or the client said no, or nothing is set up: the message says why, in words."""


class Unreached(RemarkableError):
    """The cloud gave no answer: whether the request was carried out is not known."""


class _ClientTimeout(RemarkableError):
    """The rmapi subprocess timed out."""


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


def _tree_cache() -> Path:
    return home() / "tree.cache"


def _seed_tree_cache(scratch_cache: Path) -> bytes | None:
    try:
        data = _tree_cache().read_bytes()
        scratch_cache.parent.mkdir(parents=True, exist_ok=True)
        scratch_cache.write_bytes(data)
    except OSError:
        return None   # a cold listing still works
    return data


def _keep_tree_cache(scratch_cache: Path, seed: bytes | None) -> None:
    kept = _tree_cache()
    try:
        data = scratch_cache.read_bytes()
        if data == seed or not isinstance(json.loads(data), dict):
            return
        try:
            if kept.read_bytes() == data:
                return
        except OSError:
            pass
        # Publish whole files so another process can copy the cache while this one updates it.
        with tempfile.NamedTemporaryFile(dir=kept.parent, prefix=".tree-", delete_on_close=False) as staged:
            staged.write(data)
            staged.flush()
            os.replace(staged.name, kept)
    except (OSError, ValueError, RecursionError):
        pass   # the cache is only a way to save cloud requests


def _call(args: list[str], cwd: str | None = None, timeout: int = CALL_TIMEOUT_S) -> str:
    """Run the client non-interactively (-ni: it never waits for a code) and return its output, or raise in words."""
    if not installed() or not paired():
        raise RemarkableError(NOT_SET_UP)
    with tempfile.TemporaryDirectory(prefix="rmapi-") as scratch:
        scratch_cache = Path(scratch) / CLIENT_TREE_CACHE
        seed = _seed_tree_cache(scratch_cache)
        try:
            proc = subprocess.run([str(rmapi()), "-ni", *args], cwd=cwd or scratch, env=_env(scratch),
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise _ClientTimeout(f"the reMarkable cloud did not answer within {timeout} s") from None
        # rmapi writes in place, so a failed run may have left an incomplete cache; one unpaired meanwhile leaves none
        if proc.returncode == 0 and paired():
            _keep_tree_cache(scratch_cache, seed)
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
    _tree_cache().unlink(missing_ok=True)   # may be another account's; a refused code keeps it with the pairing
    return [*done, "paired with the reMarkable cloud"]


def unpair() -> bool:
    """Forget the pairing; True when there was one. (The paired client stays listed in the account's devices until
    the operator removes it at my.remarkable.com.)"""
    there = config().exists()
    config().unlink(missing_ok=True)
    _tree_cache().unlink(missing_ok=True)
    return there


def _nodes(path: str = "/") -> list[dict]:
    for timeout in LIST_ATTEMPTS_S:
        try:
            out = _call(["-json", "find", path], timeout=timeout)   # -json is the client's flag, before the command
        except _ClientTimeout:
            continue
        break
    else:
        raise _ClientTimeout(f"the reMarkable cloud did not answer within {sum(LIST_ATTEMPTS_S):g} s")
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        raise RemarkableError(f"the client answered something other than JSON: {out[:200]!r}") from None
    if not isinstance(rows, list):   # never read as "no documents"
        raise RemarkableError(f"the client answered {type(rows).__name__}, not a list of documents: {out[:200]!r}")
    return [r for r in rows if isinstance(r, dict)]


def _parents(node: dict, by_id: dict[str, dict]) -> list[dict]:
    """The folders that hold a node, outermost first."""
    out, seen, parent = [], set(), node.get("parent") or ""
    while parent and parent in by_id and parent not in seen:
        seen.add(parent)
        out.insert(0, by_id[parent])
        parent = by_id[parent].get("parent") or ""
    return out


def tree(nodes: list[dict]) -> list[dict]:
    """[{id, name, kind, modified, page, parent, folder}] of the documents and folders outside the trash, newest
    first. kind is "document" or "folder"; folder is the path of what holds it ("" for the home)."""
    by_id = {n.get("id") or "": n for n in nodes}
    out = []
    for n in nodes:
        kind = {"DocumentType": "document", "CollectionType": "folder"}.get(n.get("type") or "")
        held = _parents(n, by_id)
        top = (held[0] if held else n).get("parent") or ""
        # the client lists what a trashed folder holds but not the folder: whatever does not hang from the home is gone
        if not kind or n.get("id") in (None, "", TRASH) or top or TRASH in (h["id"] for h in held):
            continue
        out.append({"id": n["id"], "name": n.get("name") or "", "kind": kind, "modified": n.get("modifiedClient") or "",
                     "page": n.get("currentPage"), "parent": n.get("parent") or "",
                     "folder": "/".join(h.get("name") or "?" for h in held)})
    out.sort(key=lambda r: r["modified"], reverse=True)
    return out


def rows() -> list[dict]:
    """tree() of the cloud now."""
    return tree(_nodes("/"))


def documents(limit: int = 50) -> list[dict]:
    """rows()'s documents, newest first."""
    return [r for r in rows() if r["kind"] == "document"][:limit]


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
CLOUD_HOST = "https://internal.cloud.remarkable.com"
UPLOAD_URL = f"{CLOUD_HOST}/doc/v2/files"
MIME = {".pdf": "application/pdf", ".epub": "application/epub+zip"}
LISTED_WAITS_S = (0, 2, 4)
MAYBE = "{!r} may have arrived all the same: look at the documents before sending it again"
MAX_DEPTH = 5
COMMIT_TRIES = 4
TOKEN_SPARE_S = 300


def _curl(url: str, headers: dict[str, str], body: Path | None = None, timeout: int = CALL_TIMEOUT_S,
          method: str = "POST") -> tuple[int, bytes]:
    """(HTTP status, body) of one request with curl (the system's certificates). The headers, which carry a token, go
    in a 0600 file beside the pairing, never on a command line."""
    with tempfile.TemporaryDirectory(dir=home(), prefix=".curl-") as tmp:
        hdr, out = Path(tmp) / "headers", Path(tmp) / "answer"
        fd = os.open(hdr, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("".join(f"{k}: {v}\n" for k, v in headers.items()))
        sent = ["--data-binary", f"@{body}"] if body else [] if method == "GET" else ["-H", "Content-Length: 0"]
        # -q first: never the account's .curlrc, which could trace the headers
        args = ["/usr/bin/curl", "-q", "-sS", "--max-time", str(timeout), "-X", method, "-H", f"@{hdr}", *sent,
                "-o", str(out), "-w", "%{http_code}", url]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 10,
                                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        except subprocess.TimeoutExpired:
            raise Unreached(f"the reMarkable cloud did not answer within {timeout} s") from None
        code = proc.stdout.strip()
        if proc.returncode != 0 or not code.isdigit():
            raise Unreached(f"could not reach the reMarkable cloud (curl exit {proc.returncode}: "
                            f"{_plain(proc.stderr)})")
        return int(code), out.read_bytes() if out.exists() else b""   # no file: an answer without a body


def _plain(text: str | None) -> str:
    """A cloud or curl message fit to show: one line, short, anything token-like (long runs of token characters) cut
    out, so a body or a diagnostic that echoes a bearer never reaches an instance."""
    return re.sub(r"[A-Za-z0-9._~+/=-]{32,}", "…", " ".join((text or "").split()))[:160]


def _expires(token: str) -> float:
    """When a user token (a JWT) stops working, in epoch seconds; 0 when it does not say."""
    try:
        body = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"])
    except (IndexError, KeyError, ValueError, TypeError):
        return 0.0


_minted: dict[str, str] = {}   # the device token and the last user token made from it
_refused: set[str] = set()     # user tokens the cloud no longer takes, though not run out


def _user_token() -> str:
    """The cloud's short-lived bearer: the one the client keeps in the pairing, or the last one made here, while it
    has minutes left; else a fresh one from the device token. The cloud refuses a new one per call (HTTP 429)."""
    try:
        conf = config().read_text()
    except OSError:
        raise RemarkableError(NOT_SET_UP) from None
    device, kept = (re.search(rf"(?im)^{key}:[ \t]*(\S+)", conf) for key in ("devicetoken", "usertoken"))
    if not device:
        raise RemarkableError(NOT_SET_UP)
    for token in (kept.group(1) if kept else "", _minted.get(device.group(1), "")):
        if token not in _refused and _expires(token) > time.time() + TOKEN_SPARE_S:
            return token
    try:
        code, body = _curl(f"{AUTH_HOST}/token/json/2/user/new", {"Authorization": f"Bearer {device.group(1)}"})
    except Unreached as e:   # nothing was asked of the account yet: a plain failure, not an unknown outcome
        raise RemarkableError(str(e)) from None
    if code in (401, 403):
        raise RemarkableError("the reMarkable pairing is no longer accepted: pair again in the SHAFT app "
                              "(Settings → reMarkable)")
    if code == 429:
        raise RemarkableError("the reMarkable cloud asks to slow down (HTTP 429): try again in a minute")
    token = body.decode("ascii", "replace").strip()
    if code != 200 or not token:
        raise RemarkableError(f"the reMarkable cloud refused a user token (HTTP {code})")
    _minted.clear()
    _minted[device.group(1)] = token
    return token


def _authed(url: str, headers: dict[str, str], body: Path | None = None, method: str = "POST") -> tuple[int, bytes]:
    """_curl with the user token; once more with a fresh one when the cloud refuses it (HTTP 401: nothing was done)."""
    for last in (False, True):
        token = _user_token()
        code, raw = _curl(url, {"Authorization": f"Bearer {token}", **headers}, body, method=method)
        if code == 401:
            _refused.add(token)
        if code != 401 or last:
            return code, raw
    raise AssertionError("unreachable")


def _request(method: str, path: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
    """remarkable_sync's way to the operator's account."""
    with tempfile.TemporaryDirectory(dir=home(), prefix=".sync-") as tmp:
        sent = None
        if body is not None:
            sent = Path(tmp) / "body"
            sent.write_bytes(body)
        try:
            return _authed(CLOUD_HOST + path, headers, sent, method)
        except Unreached as e:
            raise remarkable_sync.Unreached(str(e)) from None


def _commit(plan: Callable[[list[dict]], tuple[dict[str, dict], object]], made: _Made) -> object:
    """Plan on the account as it is and make the change in one commit (remarkable_sync.change), planning again when
    the tablet or anyone else changed something meanwhile. `plan` gets tree() rows without what this change uploaded
    and returns (changes, what to return); a folder it still needs is made first (_Made.Needed) and the plan starts
    over with it there. RemarkableError: nothing was changed, unless it says otherwise."""
    stale = 0
    try:
        while stale < COMMIT_TRIES:
            base = remarkable_sync.snapshot(_request, made.ids())
            for wait in LISTED_WAITS_S:   # the client's listing can lag the tree: not the same as deleted
                now = rows()
                if made.ids() <= {r["id"] for r in now}:
                    break
                time.sleep(wait)
            made.check(now)
            try:
                changes, result = plan([r for r in now if r["id"] not in made.ids()])
            except _Made.Needed as needed:
                made.folder(*needed.args)
                continue
            try:
                remarkable_sync.change(_request, changes | made.unused(changes, now), base)
                return result
            except remarkable_sync.Stale:
                stale += 1
    except (remarkable_sync.SyncError, RemarkableError) as e:
        raise RemarkableError(f"{e}{made.left()}") from None
    raise RemarkableError("the reMarkable kept changing meanwhile, so the change was not made"
                          + made.left())


class _Made:
    """What one change uploaded before its commit: at most a document, and the folders its path lacks. The cloud puts
    them in the home; the commit puts them in place, only while they are still there untouched."""

    class Needed(Exception):
        """A folder to make before the plan can be: (its place from the end of the path, its name)."""

    def __init__(self, document: str = ""):
        self.document, self.folders = document, {}

    def ids(self) -> set[str]:
        return {i for i in (self.document, *self.folders.values()) if i}

    def check(self, now: list[dict]) -> None:
        home = {r["id"] for r in now if not r["parent"]}
        if self.ids() - home:
            raise RemarkableError("what was just uploaded was already moved or deleted on the tablet: nothing else was "
                                  "changed")

    def folder(self, place_: tuple[int, str]) -> None:
        self.folders[place_] = _upload(b"", "folder", place_[1])

    def fill(self, to: dict, changes: dict[str, dict]) -> str:
        """The id of the folder place() leads to, with what nests its new parts added to `changes`."""
        parent = to["parent"]
        for n, name in enumerate(to["missing"]):
            place_ = (len(to["missing"]) - n, name)
            if place_ not in self.folders:
                raise self.Needed(place_)
            made = self.folders[place_]
            changes[made] = {"parent": parent}
            parent = made
        return parent

    def unused(self, changes: dict[str, dict], now: list[dict]) -> dict[str, dict]:
        """The folders the last plan no longer needs (the tablet made them meanwhile): to the trash, except one
        something was put in, now or by this change."""
        held = {r["parent"] for r in now} | {c.get("parent") for c in changes.values()}
        return {i: {"parent": TRASH} for i in self.folders.values() if i not in changes and i not in held}

    def left(self) -> str:
        if not self.folders:
            return ""
        return ". Folders already made, empty: " + ", ".join(f"{name!r} ({i})" for (_, name), i in self.folders.items())


def _upload(data: bytes, mime: str, name: str) -> str:
    """Upload into the home through the cloud's own simple endpoint, the one reMarkable's web app and browser
    extension use: the cloud makes the document itself (content, page data), in the format the current tablets and
    apps open, or with mime "folder" and no data an empty folder. (The client's own `put` writes an older document
    format the current apps fail to load.) Returns the new id."""
    meta = base64.b64encode(json.dumps({"file_name": name}).encode("utf-8")).decode("ascii")
    with tempfile.TemporaryDirectory(dir=home(), prefix=".upload-") as tmp:
        body = Path(tmp) / "document"
        body.write_bytes(data)
        try:
            code, raw = _authed(UPLOAD_URL, {"rm-meta": meta, "rm-source": "RoR-Browser", "Content-Type": mime},
                                body if data else None)
        except Unreached as e:
            raise Unreached(f"{e}. {MAYBE.format(name)}") from None
    text = raw.decode("utf-8", "replace")
    try:
        answer = json.loads(text)
    except json.JSONDecodeError:
        answer = None
    if code not in (200, 201) or not isinstance(answer, dict) or not answer.get("docID"):
        said = f"(HTTP {code}): {_plain(text)}"
        if code < 300 or code >= 500:   # taken without saying where, or an error on the way back
            raise Unreached(f"the reMarkable cloud did not confirm the upload {said}. {MAYBE.format(name)}")
        raise RemarkableError(f"the reMarkable cloud refused the upload {said}")
    return str(answer["docID"])


# -- organising ---------------------------------------------------------------------------------------------------------
def place(rows: list[dict], folder: str) -> dict:
    """Where a folder path ("Work/Contracts", "" for the home) or a folder's id leads in tree() rows: {parent: the id
    of the deepest folder that exists, missing: [names still to make below it], path}."""
    wanted = (folder or "").strip()
    folders = [r for r in rows if r["kind"] == "folder"]
    if hit := next((f for f in folders if f["id"] == wanted), None):
        return {"parent": hit["id"], "missing": [], "path": "/".join(filter(None, (hit["folder"], hit["name"])))}
    if ID_RE.fullmatch(wanted):   # an id of nothing there now: never a folder of that name
        raise RemarkableError(f"no folder with id {wanted} on the reMarkable (outside its trash)")
    names = [clean_name(part) for part in wanted.split("/") if part.strip()]
    if len(names) > MAX_DEPTH:
        raise RemarkableError(f"folders go at most {MAX_DEPTH} deep")
    parent, missing, path = "", list(names), []
    while missing:
        below = [f for f in folders if f["parent"] == parent and f["name"].casefold() == missing[0].casefold()]
        below = [f for f in below if f["name"] == missing[0]] or below
        if len(below) > 1:
            raise RemarkableError(f"{len(below)} folders are called {missing[0]!r} there: give the id of one ("
                                  + ", ".join(f["id"] for f in below[:5]) + ")")
        if not below:
            break
        parent = below[0]["id"]
        path.append(below[0]["name"])
        missing.pop(0)
    return {"parent": parent, "missing": missing, "path": "/".join([*path, *missing])}


def _items(rows: list[dict], ids: list[str]) -> list[dict]:
    """The rows of these ids. Ids only: names repeat on a tablet, and a change must not land on the wrong document."""
    by_id = {r["id"]: r for r in rows}
    if unknown := [i for i in ids if i not in by_id]:
        raise RemarkableError("no document or folder with id " + ", ".join(repr(i)[:60] for i in unknown[:5])
                              + " on the reMarkable (outside its trash): take ids from remarkable_list; nothing was changed")
    return [by_id[i] for i in dict.fromkeys(ids)]


def plan_move(rows: list[dict], ids: list[str], folder: str | None, name: str | None) -> dict:
    """What move() will do, checked against tree() rows, or RemarkableError: {items, to: place() or None, name}."""
    items = _items(rows, ids)
    if folder is None and not name:
        raise RemarkableError("say where to move them (folder) or the new name")
    if name and len(items) != 1:
        raise RemarkableError("a new name goes to one document or folder at a time")
    to = None if folder is None else place(rows, folder)
    if to:
        by_id = {r["id"]: r for r in rows}
        above, at = set(), to["parent"]
        while at in by_id and at not in above:
            above.add(at)
            at = by_id[at]["parent"]
        if inside := next((i for i in items if i["id"] in above), None):
            raise RemarkableError(f"the folder {inside['name']!r} cannot go inside itself")
    return {"items": items, "to": to, "name": clean_name(name) if name else None}


def plan_trash(rows: list[dict], ids: list[str]) -> list[dict]:
    """The rows trash() will move to the trash, or RemarkableError. A folder goes only with everything in it named too:
    emptying one by surprise is how documents get lost."""
    items = _items(rows, ids)
    going = {i["id"] for i in items}
    for item in items:
        left = [r["name"] for r in rows if r["parent"] == item["id"] and r["id"] not in going]
        if left:
            raise RemarkableError(f"the folder {item['name']!r} still holds {len(left)} ({', '.join(left[:5])}"
                                  f"{'…' if len(left) > 5 else ''}): move them out or name them too; nothing was changed")
    return items


def move(ids: list[str], folder: str | None = None, name: str | None = None) -> dict:
    """Move documents and folders into a folder (made when missing; "" is the home) and/or rename one, in one commit.
    Returns the plan carried out."""
    made = _Made()

    def planned(now: list[dict]) -> tuple[dict[str, dict], dict]:
        plan = plan_move(now, ids, folder, name)
        changes: dict[str, dict] = {}
        parent = made.fill(plan["to"], changes) if plan["to"] else None
        for item in plan["items"]:
            changes[item["id"]] = {**({"parent": parent} if parent is not None else {}),
                                   **({"visibleName": plan["name"]} if plan["name"] else {})}
        return changes, plan
    return _commit(planned, made)


def trash(ids: list[str]) -> list[dict]:
    """Move documents and empty folders to the tablet's trash, where the operator can restore them."""
    def planned(now: list[dict]) -> tuple[dict[str, dict], list[dict]]:
        items = plan_trash(now, ids)
        # what goes inside a folder that goes too stays in it, so restoring the folder restores it whole
        going = {i["id"] for i in items}
        return {i["id"]: {"parent": TRASH} for i in items if i["parent"] not in going}, items
    return _commit(planned, _Made())


def plan_send(rows: list[dict], title: str, folder: str | None, replaces: str | None) -> dict:
    """What send() will do, checked against tree() rows: {name, to: place(), old: the row replaced or None}."""
    old = None
    if replaces:
        old = _items(rows, [replaces])[0]
        if old["kind"] != "document":
            raise RemarkableError(f"{old['name']!r} is a folder: replaces takes a document's id")
    to = place(rows, folder if folder is not None else old["parent"] if old else "")
    base = clean_name(title or (old["name"] if old else ""))
    taken = set() if to["missing"] else {r["name"] for r in rows if r["parent"] == to["parent"] and r is not old}
    name, k = base, 2
    while name in taken:
        name, k = f"{base} ({k})", k + 1
    return {"name": name, "to": to, "old": old}


def send(data: bytes, suffix: str, title: str, folder: str | None = None, replaces: str | None = None) -> dict:
    """Upload one PDF or EPUB into a folder (made when missing; the home by default). A name already there gets " (2)",
    " (3)"…. With `replaces` (a document's id) the new one takes that one's folder, and its name when no title is
    given, and the old one goes to the trash in the same commit. Returns {id, name, path, listed, old, problem}:
    `problem` says why the rest was not done, or not confirmed; the document itself was uploaded."""
    suffix = check_file(data, suffix)
    first = plan_send(rows(), title, folder, replaces)
    doc_id = _upload(data, MIME[suffix], first["name"])   # never repeated: a second POST would make a second document
    sent = {"id": doc_id, "name": first["name"], "path": first["to"]["path"], "old": first["old"], "listed": True,
            "problem": None}
    made = _Made(doc_id)

    def planned(now: list[dict]) -> tuple[dict[str, dict], dict]:
        plan = plan_send(now, title, folder, replaces)
        changes: dict[str, dict] = {}
        changes[doc_id] = {"parent": made.fill(plan["to"], changes), "visibleName": plan["name"]}
        if plan["old"]:
            changes[plan["old"]["id"]] = {"parent": TRASH}
        return changes, {**sent, "name": plan["name"], "path": plan["to"]["path"], "old": plan["old"]}
    if first["to"]["path"] or first["old"]:
        try:
            return _commit(planned, made)
        except RemarkableError as e:   # uploaded all the same: an error here would have it sent twice
            return {**sent, "path": "", "old": None, "problem": str(e)}
    for wait in LISTED_WAITS_S:   # the listing can lag the upload by a moment
        try:
            if any(n.get("id") == doc_id for n in _nodes("/")):
                return sent
        except RemarkableError:
            pass
        time.sleep(wait)
    return {**sent, "listed": False}   # accepted by the cloud, not listed yet: said so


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


_READING = re.compile(r"annotated\.pdf|page-\d+\.png|notes\.md")      # what a reading writes; the rest is the instance's
_CHANGED = re.compile(r"^reMarkable document \S+, changed (.+?); \d+ pages", re.M)
_KEPT = re.compile(r"\d{4}-\d\d-\d\d \d\d\.\d\d [0-9a-f]{8}")
_WRITING = ".writing"                    # there while a reading is being written: what is in the folder is no whole one


def _reading_digest(files: dict[str, bytes]) -> str:
    """What the operator wrote, as the notes and the pictures have it. Not the tablet's change time, which moves when a
    document is only opened, nor annotated.pdf, whose bytes differ at every rendering."""
    h = hashlib.sha256()
    for name in sorted(files.keys() - {"annotated.pdf"}):
        data = files[name]
        if name == "notes.md":
            data = _CHANGED.sub("", data.decode("utf-8", "replace"), count=1).encode("utf-8")
        h.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _keep_reading(root: Path, folder: str, files: dict[str, bytes], digest: str) -> None:
    """Copy the reading in `folder` to earlier/<when the document had changed> <digest>/, whole or not at all: it is
    written beside and then renamed."""
    notes = files.get("notes.md", b"").decode("utf-8", "replace")
    try:
        at = datetime.fromisoformat(_CHANGED.search(notes)[1]).astimezone()
    except (TypeError, ValueError, OverflowError, OSError):       # no such line, or no time in it: when it was written
        at = datetime.fromtimestamp(core.file_stamp(root, f"{folder}/{min(files)}")[2] / 1e9)
    earlier, name = f"{folder}/earlier", f"{at:%Y-%m-%d %H.%M} {digest[:8]}"
    core.safe_mkdir(root, earlier)                                # refused when it is a link
    if name in core.list_beneath(root, earlier):                  # kept by a reading that then stopped midway
        return
    for old in core.list_beneath(root, f"{earlier}/.new"):
        core.unlink_beneath(root, f"{earlier}/.new/{old}")
    for file, data in files.items():
        if file == "notes.md":                                    # its links lead to the kept pictures
            data = notes.replace(f"{folder}/", f"{earlier}/{name}/").encode("utf-8")
        core.safe_write_bytes(root, f"{earlier}/.new/{file}", data)
    core.set_aside(root, f"{earlier}/.new", name)


def store_reading(root: Path, folder: str, made: dict[str, bytes]) -> int:
    """Write a reading's files into `folder`, after keeping the one there if it says something else (#425). Returns how
    many earlier readings are kept. If that one cannot be kept, nothing is changed."""
    there = core.list_beneath(root, folder)
    old = [name for name in there if _READING.fullmatch(name)]
    if old and _WRITING not in there:
        try:
            files = {name: core.safe_read_bytes(root, f"{folder}/{name}") for name in old}
            if (digest := _reading_digest(files)) != _reading_digest(made):
                _keep_reading(root, folder, files, digest)
        except (OSError, ValueError, core.UnsafePath) as e:
            raise RemarkableError(f"could not keep the earlier reading in {folder}/earlier ({type(e).__name__}): "
                                  "nothing was changed") from None
    core.safe_write_bytes(root, f"{folder}/{_WRITING}", b"")
    for name in old:
        if name not in made:
            core.unlink_beneath(root, f"{folder}/{name}")
    for name, data in made.items():
        core.safe_write_bytes(root, f"{folder}/{name}", data)
    core.unlink_beneath(root, f"{folder}/{_WRITING}")
    return sum(1 for name in core.list_beneath(root, f"{folder}/earlier") if _KEPT.fullmatch(name))


def remove_install() -> None:
    """Everything in .supervisor/remarkable (`shaft remarkable off --forget`): the client, the environment, the
    pairing."""
    shutil.rmtree(home(), ignore_errors=True)

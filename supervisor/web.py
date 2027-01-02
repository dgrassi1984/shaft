"""`shaft web`: the web UI for managing the instances — the control panel of `shaft top` in a
browser, for the tailnet only. Stdlib only, run by the system Python like every launchd service (core.PYTHON).

  shaft web on       install the service (com.shaft.web) and expose it with `tailscale serve` (never Funnel)
  shaft web on --local             install it without Tailscale: sets SHAFT_WEB_LOCAL=on, exposes nothing
  shaft web restart [--force] [--json]   restart it in its current mode (no tailscale serve; it picks up saved
                                   settings); refused while an instance is replying unless forced
  shaft web off      stop it and remove it from the tailnet
  shaft web status   the service, the URL, the paired browsers
  shaft web pair [--name NAME]     a one-time link that pairs the browser you open it in
  shaft web pair --local [--name NAME] [--json]   pair the Mac app on this Mac directly: its base URL, device id and
                                   secret (the bearer), shown once, acting as api.LOCAL_LOGIN
  shaft web unpair DEVICE | --all  revoke a paired browser

Who may use it: a request needs BOTH
  - a Tailscale-User-Login in SHAFT_API_LOGINS (set by `tailscale serve`; the server listens on 127.0.0.1 only), and
  - a paired browser's cookie. `shaft web pair` prints a link valid for PAIR_MINUTES, usable once; opening it shows a
    button, and pressing it (a POST: a link preview cannot spend it) sets an HttpOnly, Secure, SameSite=Lax
    cookie: Lax, not Strict, so it rides on a top-level GET from another site — Google's redirect back to
    /google/callback (web_google.py) — while another site's POST still carries none. Only a hash of the cookie's secret is kept (.supervisor/web/devices.json).
Any process on the Mac could forge the login header to 127.0.0.1; none can forge the cookie. Instances cannot reach
the port at all: a run's sandbox allows only the LLM, embed, broker and egress ports, and serve() refuses to listen
on a port a run may reach.

One exception, off by default: with SHAFT_WEB_LOCAL on, a request to /app/v1 (the native apps' API, app_api.py) whose
Host is this Mac's loopback at the web port (local_hosts) and which carries none of the headers tailscale serve's proxy
adds (PROXY_HEADERS) skips the login and Host checks — the Mac app on this Mac, without Tailscale. A request through
`tailscale serve` can name any Host, so one with such a header always takes the tailnet path. A local request is marked
`local`; app_api then needs the paired device's bearer for every route, acts as that device's recorded login (never
the forgeable header) and refuses /pair. The pages stay tailnet-only.

Every request must also name this host (Host is the tailnet name: no DNS rebinding), and every POST must come from
this page — Sec-Fetch-Site same-origin, or an Origin naming this host — and carry the CSRF token derived from the
browser's own cookie. Every response carries a Content-Security-Policy without inline script.

The web UI adds no authority: what it shows comes from the supervisor's own readers (dashboard, panel), as in
`shaft top`, and (from M2) every action runs the same CLI subcommand.
"""
from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import signal
import socket
import stat
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import BinaryIO, Callable

from . import apns, mailbox, speech, surface, web_icons, web_pages
from .artifacts import POLICY as ARTIFACT_PAGE_POLICY
from .artifacts import TEXT_HEADER_POLICY as TEXT_ARTIFACT_CSP
from .artifacts import HEADER_POLICY as ARTIFACT_CSP    # an artifact page's own policy (_secured, _artifact)
from .web_views import TEXT_TYPES                  # files shown as text: Files, messages, the documents panel
from .web_pages import Html
from .httpserver import LocalServer
from .core import EMBED_PORT, LLM_PORTS, SUP_DIR, UnsafePath, knob, on_off, port, log, read_beneath

PORT, _ = knob(   # not 8782: that is the embed port, which runs reach
    "SHAFT_WEB_PORT", "8785", port, "the web UI's local port (tailscale serve forwards to it)", group="Ports and paths",
    services=("web",), web=False)
HTTPS_PORT, _ = knob(
    "SHAFT_WEB_HTTPS_PORT", "8444", port, "the web UI's https port on the tailnet (tailscale serve)",
    group="Ports and paths", services=("web",), web=False)
WEB_HOSTS, _ = knob(
    "SHAFT_WEB_HOSTS", "", lambda s: {h.strip().lower() for h in s.split(",") if h.strip()},
    "the host names the web UI answers to, comma-separated (empty: the tailnet name `shaft web on` recorded)",
    group="Ports and paths", services=("web",), web=False)
LOCAL, _ = knob(
    "SHAFT_WEB_LOCAL", "off", on_off,
    "on: the Mac app on this Mac reaches /app/v1 at 127.0.0.1 with a paired device's bearer, no Tailscale needed; "
    "the pages stay tailnet-only", group="Ports and paths", services=("web",), web=False)
PAIR_MINUTES = 10
DEFAULT_BODY_LIMIT = 1_000_000
COOKIE = "shaft_device"
COOKIE_DAYS = 400                                           # the longest a browser keeps a cookie
STATIC = Path(__file__).resolve().parent / "web_static"
# blob: images are the composer's previews of files picked in this page (URL.createObjectURL), nothing fetched
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")


def allowed_logins() -> set[str]:
    from .api import allowed_logins as logins             # one list for the API and the web UI
    return logins()


_hosts: dict = {"at": 0.0, "hosts": set()}


def tailnet_hosts() -> set[str]:
    """This Mac's tailnet name with the https port, asked of tailscale now. Works from a terminal; under launchd the
    Mac app's CLI refuses to run outside the GUI session ("Tailscale.CLIError error 3"), so the service never asks
    it: `shaft web on` records the answer (record_hosts) and the service reads that (live, 2026-10-19)."""
    from .api import _tailscale
    try:
        st = json.loads(_tailscale("status", "--json").stdout or "{}")
    except (OSError, ValueError):
        st = {}
    name = (st.get("Self", {}).get("DNSName") or "").rstrip(".").lower()
    return ({f"{name}:{HTTPS_PORT}"} | ({name} if HTTPS_PORT == 443 else set())) if name else set()


def record_hosts() -> set[str]:
    """Ask tailscale for this Mac's tailnet name and keep it for the service (.supervisor/web/hosts.json)."""
    hosts = tailnet_hosts()
    if hosts:
        _write("hosts.json", {"hosts": sorted(hosts), "recorded": datetime.now().isoformat(timespec="seconds")})
    return hosts


def allowed_hosts() -> set[str]:
    """The names this UI answers to: SHAFT_WEB_HOSTS if set, else the tailnet name `shaft web on` recorded, else (no
    record yet: a terminal) tailscale's answer now."""
    if WEB_HOSTS:
        return WEB_HOSTS
    if time.time() - _hosts["at"] > 60:
        recorded = _read("hosts.json").get("hosts")
        hosts = {str(h).lower() for h in recorded} if isinstance(recorded, list) and recorded else tailnet_hosts()
        _hosts.update(at=time.time(), hosts=hosts)
    return _hosts["hosts"]


# What tailscale serve's reverse proxy adds to every request it forwards (lower case, as Request.headers): a request
# with any of them came through the tailnet, whatever Host it names, so it never takes the loopback path.
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-forwarded-host", "tailscale-user-login", "tailscale-user-name")


def local_hosts() -> set[str]:
    """The names a loopback request to /app/v1 may carry when SHAFT_WEB_LOCAL is on (the Mac app on this Mac)."""
    return {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def url() -> str:
    hosts = sorted(allowed_hosts())
    return f"https://{hosts[0]}" if hosts else "(tailscale is not running)"


# -- paired browsers -------------------------------------------------------------------------------------------------
_lock = threading.Lock()


def _store(name: str) -> Path:
    return SUP_DIR / "web" / name


def _read(name: str) -> dict:
    try:
        data = json.loads(_store(name).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(name: str, data: dict) -> None:
    path = _store(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.chmod(0o600)
    os.replace(tmp, path)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_pairing(device: str) -> str:
    """A one-time link that pairs the browser it is opened in as `device`."""
    token = secrets.token_urlsafe(32)
    with _lock:
        pending = {k: v for k, v in _read("pairing.json").items() if v.get("expires", 0) > time.time()}
        pending[_digest(token)] = {"device": device, "expires": time.time() + PAIR_MINUTES * 60}
        _write("pairing.json", pending)
    log(f"web: pairing link made for {device!r} (valid {PAIR_MINUTES} min, once)")
    return f"{url()}/pair?t={token}"


def _pairing(token: str) -> dict | None:
    p = _read("pairing.json").get(_digest(token))
    return p if p and p.get("expires", 0) > time.time() else None


def _use_pairing(token: str, login: str, platform: str = "") -> tuple[str, str] | None:
    """Spend the link: (device id, secret) for the cookie or native app bearer (`platform` "ios", "macos", or
    "android"). Return None if the link is unknown, used or expired."""
    with _lock:
        pending = _read("pairing.json")
        p = pending.pop(_digest(token), None)
        _write("pairing.json", pending)
    if not p or p.get("expires", 0) <= time.time():
        return None
    return add_device(p["device"], login, platform)


def add_device(name: str, login: str, platform: str = "") -> tuple[str, str]:
    """Record a browser or native app (`platform` "ios", "macos", or "android") acting as `login`.
    Return (device id, secret). Store only the hash of the cookie or bearer secret, which is shown once."""
    dev, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
    now = datetime.now().isoformat(timespec="seconds")
    with mailbox.device_lock(_store("devices.json").parent):
        devices = _read("devices.json")
        devices[dev] = {"name": name, "login": login, "created": now, "last_seen": now,
                        "hash": _digest(secret), **({"platform": platform} if platform else {})}
        _write("devices.json", devices)
    log(f"web: {f'{platform} app' if platform else 'browser'} paired as {name!r} ({dev}, login {login})")
    return dev, secret


def _device_records() -> dict:
    """Read fresh pairing records, distinguishing a missing file from an unreadable one."""
    try:
        data = json.loads(_store("devices.json").read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Invalid pairing records.")
    return data


def devices() -> dict:
    try:
        return _device_records()
    except (OSError, ValueError):
        return {}


def unpair(device: str | None = None) -> int:
    """Revoke one paired browser or app (by id or name), or all with None. Returns how many were revoked. Its push
    subscription goes with it — a revoked phone kept getting a lock-screen push and a badge for every reply (W1) — and
    so do an app's APNs token and its seen marks (web_seen)."""
    from . import web_seen, webpush
    with mailbox.device_lock(_store("devices.json").parent):
        ds = _read("devices.json")
        gone = [k for k, v in ds.items() if device is None or device in (k, v.get("name"))]
        if gone:
            # If rotation fails, leave the devices paired so a retry still rotates the key.
            mailbox.rotate(_store(mailbox.FILENAME))
            for k in gone:
                del ds[k]
            _write("devices.json", ds)
    for k in gone:
        webpush.unsubscribe(k)
        apns.unregister(k)
        apns.unregister_widgets(k)
        web_seen.forget(k)
    if gone:
        log(f"web: unpaired {', '.join(gone)}")
    return len(gone)


def mailbox_key(dev: str, platforms: tuple[str, ...]) -> dict[str, str] | None:
    """Read the current key for a native device that is still paired."""
    with mailbox.device_lock(_store("devices.json").parent):
        _check_mailbox_device(dev, platforms)
        return mailbox.read_key(_store(mailbox.FILENAME))


@contextlib.contextmanager
def mailbox_send(dev: str, platforms: tuple[str, ...], key_id: str):
    """Keep revocation and key rotation ordered with acceptance of a courier send."""
    with mailbox.device_lock(_store("devices.json").parent):
        _check_mailbox_device(dev, platforms)
        current = mailbox.read_key(_store(mailbox.FILENAME))
        yield current is not None and current["id"] == key_id


class MailboxUnpaired(Exception):
    pass


def _check_mailbox_device(dev: str, platforms: tuple[str, ...]) -> None:
    if devices().get(dev, {}).get("platform") not in platforms:
        raise MailboxUnpaired


def set_mailbox(dev: str, platforms: tuple[str, ...], on: bool) -> None:
    with mailbox.device_lock(_store("devices.json").parent):
        _check_mailbox_device(dev, platforms)
        path = _store(mailbox.FILENAME)
        if on:
            mailbox.key_for(path)
        else:
            path.unlink(missing_ok=True)


def device_from_cookie(cookie_header: str) -> tuple[str, str] | None:
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and "." in v:
            dev, _, secret = v.partition(".")
            return dev, secret
    return None


def _paired(cookie_header: str) -> tuple[str, str] | None:
    """(device id, secret) when the cookie is a paired browser's; its last_seen is refreshed every few minutes."""
    got = device_from_cookie(cookie_header)
    return got if got and paired_device(*got) else None


def paired_device(dev: str, secret: str) -> bool:
    """`dev`.`secret` is a paired device's — a browser's cookie or an app's bearer (app_api.device): the secret's hash,
    compared in constant time. Its last_seen is refreshed every few minutes, so `shaft web status` shows it in use."""
    rec = devices().get(dev)
    if not rec or not hmac.compare_digest(rec.get("hash", ""), _digest(secret)):
        return False
    if time.time() - _stamp(rec.get("last_seen", "")) > 300:
        with mailbox.device_lock(_store("devices.json").parent):
            ds = _read("devices.json")
            if dev in ds:
                ds[dev]["last_seen"] = datetime.now().isoformat(timespec="seconds")
                _write("devices.json", ds)
    return True


def _stamp(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return 0.0


def csrf_token(secret: str) -> str:
    return hmac.new(secret.encode(), b"shaft-web-csrf", hashlib.sha256).hexdigest()[:32]


# -- requests ---------------------------------------------------------------------------------------------------------
@dataclass
class Request:
    method: str
    target: str                     # path and query, as sent
    headers: dict                   # lower-case names
    body: bytes = b""
    path: str = ""
    query: dict = field(default_factory=dict)
    set_cookies: list = field(default_factory=list)     # cookies to send with whatever the route answers
    device: str = ""                # the paired browser's id, once _route has checked its cookie
    local: bool = False             # a loopback request to /app/v1 (SHAFT_WEB_LOCAL): no tailnet login, the bearer only
    body_stream: tuple[BinaryIO, int] | None = field(default=None, init=False)
    client_gone: Callable[[], bool] | None = field(default=None, init=False, repr=False)

    def __post_init__(self):
        split = urllib.parse.urlsplit(self.target)
        self.path = split.path
        self.query = {k: v[0] for k, v in urllib.parse.parse_qs(split.query).items()}
        self.headers = {k.lower(): v for k, v in self.headers.items()}

    def form(self) -> dict:
        """The posted fields, blank ones included: a blank "saw" means "the page showed it unset", and dropping it
        dropped the stale-edit check (M3). A field named "…[]" (ticked boxes) keeps every value, as a list."""
        return {k: v if k.endswith("[]") else v[0]
                for k, v in urllib.parse.parse_qs(self.body.decode(errors="replace"), keep_blank_values=True).items()}


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)
    # A response written as it is made (app SSE or speech): Handler writes each piece at once, with
    # no Content-Length, then closes the connection; a client that left is noticed at the next piece (Handler._pour).
    stream: Iterator[bytes] | None = None
    stall_s: float | None = None     # a stream whose client takes nothing for this long ends, when holding it costs others
    # A server restart waits for its POST response before it can stop this process.
    _after_send: Callable[[], None] | None = field(default=None, init=False, repr=False, compare=False)


def _html(status: int, text: str, headers: dict | None = None) -> Response:
    return Response(status, text.encode(), {"Content-Type": "text/html; charset=utf-8", **(headers or {})})


def _refused(text: str, detail: str = "") -> Response:
    return _html(403, web_pages.message_page("Not allowed", text, detail))


def _same_origin(req: Request) -> bool:
    site = req.headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    origin = req.headers.get("origin")
    return bool(origin) and urllib.parse.urlsplit(origin).netloc.lower() == req.headers.get("host", "").lower()


_snap: dict = {"at": 0.0, "snap": None}
_snap_lock = threading.Lock()
_rail_snap: dict = {"at": 0.0, "snap": None}
_rail_snap_lock = threading.Lock()
RAIL_ALERTS_S = 30.0


def overview() -> dict:
    """The TUI's overview data (dashboard.snapshot + panel.extras), shared by every open page for a second."""
    global _snap
    from . import dashboard, panel
    with _snap_lock:
        if _snap["snap"] is None or time.monotonic() - _snap["at"] >= 1.0:
            _snap = {"snap": panel.extras(dashboard.snapshot()), "at": time.monotonic()}
        return _snap["snap"]


def _rail_snapshot() -> dict:
    """What the rail and an instance's live line show: the instances at most a second old, and the alert count at most
    RAIL_ALERTS_S. Every open page asks for the rail every few seconds, and the alerts read whole logs."""
    from . import dashboard
    with _rail_snap_lock:
        # Read once: an action clears the overview while the live status is being read.
        held, now = _snap, time.monotonic()
        full, at = held["snap"], held["at"]
        if full is None or now - at >= RAIL_ALERTS_S:
            return overview()
        if now - at < 1.0:
            return full
        if full.get("spend", 0) is None:   # panel.extras signals a failed calculation
            return overview()
        if _rail_snap["snap"] is None or now - _rail_snap["at"] >= 1.0:
            _rail_snap.update(snap={**dashboard.snapshot(), "alerts": full.get("alerts")}, at=now)
        return _rail_snap["snap"]


def _static(name: str, versioned: bool = False) -> Response:
    path = (STATIC / name).resolve()
    editor_asset = (name in {"editor/doc-editor.js", "editor/doc-editor.css", "editor/editor.html"}
                    and path.parent == STATIC / "editor")
    if not name or (path.parent != STATIC and not editor_asset) or not path.is_file():
        return _html(404, web_pages.message_page("Not found", "No such file."))
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    # ?v= is the files' own hash (web_pages.STATIC_VERSION): that URL never changes content, so it is kept for good
    cache = "public, max-age=31536000, immutable" if versioned else "max-age=3600"
    return Response(200, path.read_bytes(), {"Content-Type": ctype, "Cache-Control": cache})


# Bounded by LAUNCH_SIZES and the two schemes. Serialize first renders so simultaneous installs draw each once.
_launch_images: dict = {}
_launch_lock = threading.Lock()


def _launch(name: str, versioned: bool) -> Response:
    match = re.fullmatch(r"([1-9][0-9]{2,3})x([1-9][0-9]{2,3})-(light|dark)\.png", name)
    if match:
        w, h, scheme = int(match[1]), int(match[2]), match[3]
        if (w, h) in web_icons.LAUNCH_SIZES:
            with _launch_lock:
                key = (w, h, scheme)
                if key not in _launch_images:
                    _launch_images[key] = web_icons.launch_png(w, h, web_pages.THEME[scheme])
                body = _launch_images[key]
            cache = "public, max-age=31536000, immutable" if versioned else "max-age=3600"
            return Response(200, body, {"Content-Type": "image/png", "Cache-Control": cache})
    return _html(404, web_pages.message_page("Not found", "No such launch image."))


def _secured(r: Response) -> Response:
    # Artifact frames and the print shell keep their own policies and can be framed by this origin.
    policy = r.headers.get("Content-Security-Policy")
    own = policy in (ARTIFACT_CSP, TEXT_ARTIFACT_CSP, PRINT_POLICY)
    if policy and not own and policy.startswith("sandbox allow-scripts allow-modals;"):
        from . import deck
        try:
            own = policy == deck.header_policy()
        except deck.Refused:
            pass
    r.headers.update({"Content-Security-Policy": policy if own else CSP, "X-Content-Type-Options": "nosniff",
                      "Referrer-Policy": "no-referrer", "X-Frame-Options": "SAMEORIGIN" if own else "DENY",
                      # a page open since before an update compares this with its own scripts' version
                      "X-Shaft-Static": web_pages.STATIC_VERSION})
    r.headers.setdefault("Cache-Control", "no-store")
    return r


def respond(req: Request) -> Response:
    r = _secured(_route(req))
    if req.method == "GET" and r.status == 200 and req.path.startswith("/fragment/"):
        # A refresh that changed nothing costs a header, not the whole feed again (~100 a minute)
        tag = web_pages.etag(r.body)
        r.headers["ETag"] = tag
        if req.headers.get("if-none-match") == tag:
            r.status, r.body = 304, b""
    if req.set_cookies:                             # a list: one Set-Cookie header each
        own = r.headers.get("Set-Cookie")
        r.headers["Set-Cookie"] = ([own] if isinstance(own, str) else own or []) + req.set_cookies
    return r


def _route(req: Request) -> Response:
    login = (req.headers.get("tailscale-user-login") or "").lower()
    app = req.path == "/app/v1" or req.path.startswith("/app/v1/")     # the native apps' JSON API (app_api.py)
    if (app and LOCAL and req.headers.get("host", "").lower() in local_hosts()
            and not any(h in req.headers for h in PROXY_HEADERS)):
        # The Mac app on this Mac, without Tailscale: no login header is read (any local process could forge one);
        # app_api needs the paired bearer for every route, acts as that device's login, and refuses /pair. A request
        # with a proxy header came through tailscale serve (which can carry any Host): it takes the tailnet path.
        req.local = True
        from . import app_api
        return app_api.route(req)
    if not login or login not in allowed_logins():
        log(f"web refused tailnet user {login or '(none)'} ({req.method} {req.path})")
        if app:
            from . import app_api
            return app_api.error(403, "login", "This API is for the operator's tailnet login only.")
        return _refused("This page is for the operator's tailnet login only.")
    if req.headers.get("host", "").lower() not in allowed_hosts():
        log(f"web refused host {req.headers.get('host')!r} ({req.method} {req.path})")
        if app:
            from . import app_api
            return app_api.error(403, "host", f"Use this Mac's tailnet address: {url()}")
        return _refused("Open this page at its tailnet address.", url())
    if app:                                         # its own credential, the bearer: never the cookie (app_api.device)
        from . import app_api
        return app_api.route(req)
    if req.path.startswith("/static/"):
        return _static(urllib.parse.unquote(req.path.removeprefix("/static/")),
                       versioned=req.query.get("v") == web_pages.STATIC_VERSION)
    if req.path.startswith("/launch/"):               # WebKit 259328: startup fetches carry no paired cookie
        return _launch(req.path.removeprefix("/launch/"), req.query.get("v") == web_pages.STATIC_VERSION)
    if req.path == "/favicon.ico":                  # asked by browsers on their own: the icon, not a refusal page
        return _static("icon-180.png")
    # The app's shell: fetched by the browser before it is paired, with nothing private in it.
    if req.path == "/manifest.webmanifest":
        return Response(200, web_pages.manifest().encode(), {"Content-Type": "application/manifest+json",
                                                             "Cache-Control": "no-cache"})
    if req.path == "/sw.js":                        # at the root: its scope is the whole app
        return Response(200, web_pages.service_worker().encode(), {"Content-Type": "text/javascript; charset=utf-8",
                                                                   "Cache-Control": "no-cache"})
    if req.path == "/offline":
        return _html(200, web_pages.offline_page())
    if req.path == "/pair":
        return _pair(req, login)
    paired = _paired(req.headers.get("cookie", ""))
    if not paired:
        # A Home Screen app has cookies of its own and no address bar: it pairs by pasting the link here.
        return _html(403, web_pages.unpaired_page(), {"X-Shaft-Pair": "required"})
    dev, secret = paired
    req.device = dev
    if _renew_due(dev):                             # the cookie's 400 days start again: a used app never lapses
        req.set_cookies.append(_device_cookie(dev, secret))
    if req.method == "POST":
        if not _same_origin(req):
            log(f"web refused a cross-site POST {req.path} (device {dev})")
            return _refused("This request did not come from this page.")
        if not hmac.compare_digest(req.headers.get("x-csrf-token", ""), csrf_token(secret)):
            log(f"web refused a POST without its token {req.path} (device {dev})")
            return _refused("This request did not come from this page.")
        return _post(req, dev)
    if req.method != "GET":
        return _html(405, web_pages.message_page("Not allowed", f"{req.method} is not supported."))
    if req.path in ("/google/login", "/google/documents", "/google/callback"):
        from . import web_google
        return web_google.route(req)
    if req.path == "/push/latest":                  # what this device's push shows: what waits for it (webpush.take)
        from . import web_alerts, webpush
        if req.headers.get("sec-fetch-site") != "same-origin":   # it takes them: never a link from another site
            return _refused("This request did not come from this page.")
        events = web_alerts.delivered(webpush.take(dev), "web")
        return Response(200, json.dumps({"events": events}).encode(),
                        {"Content-Type": "application/json", "Cache-Control": "no-store"})
    if req.path == "/push/status":                  # #23: "on" is SHAFT holding this device, not only the browser —
        from . import webpush                       # with the endpoint and key it holds, which the page compares (W5)
        return Response(200, json.dumps(webpush.status(dev)).encode(),
                        {"Content-Type": "application/json", "Cache-Control": "no-store"})
    if req.path == "/push/token":
        # The service worker's pushsubscriptionchange hands SHAFT the browser's renewed subscription (W5): a POST like
        # any other, so it needs the token, and it has no page to read it from. Every page carries it already; this
        # gives it to a same-origin request only, as /push/latest does.
        if req.headers.get("sec-fetch-site") != "same-origin":
            return _refused("This request did not come from this page.")
        return Response(200, json.dumps({"csrf": csrf_token(secret)}).encode(),
                        {"Content-Type": "application/json", "Cache-Control": "no-store"})
    try:
        r = _get(req, csrf_token(secret))
    except (Exception, SystemExit) as e:    # say what broke: an empty page reads as "nothing to show" (SystemExit:
        #                                     core.instance_root's way to say an instance is gone)
        log(f"web: {req.path} failed: {type(e).__name__}: {e}")
        why = f"{type(e).__name__}: {e}"
        if req.path.startswith("/fragment/"):
            return _html(500, web_pages.h('<p class="bad">{p} failed: {e}</p>', p=req.path, e=why))
        return _html(500, web_pages.message_page("This page failed", f"{req.path} failed: {why}",
                                                 "The error is in supervisor.log too."))
    return r or _not_found(req.path)


def _not_found(what: str) -> Response:
    return _html(404, web_pages.message_page("Not found", f"Nothing at {what}."))


def _pair(req: Request, login: str) -> Response:
    if req.method == "GET":
        p = _pairing(req.query.get("t", ""))
        if not p:
            return _html(403, web_pages.unpaired_page(expired=True))
        return _html(200, web_pages.pair_page(req.query["t"], p["device"]))
    if req.method != "POST" or not _same_origin(req):
        return _refused("This request did not come from this page.")
    form = req.form()
    token = form.get("t") or _token_from_link(form.get("link", ""))
    got = _use_pairing(token, login)
    if not got:
        return _html(403, web_pages.unpaired_page(expired=True))
    dev, secret = got
    return Response(303, b"", {"Location": "/", "Set-Cookie": _device_cookie(dev, secret)})


def _token_from_link(link: str) -> str:
    """The token of a pasted pairing link (…/pair?t=TOKEN), or the token pasted alone."""
    link = link.strip()
    if "t=" in link:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(link).query).get("t", [""])[0]
    return link


def _device_cookie(dev: str, secret: str) -> str:
    """Lax, not Strict: a link to the UI opened from another app (Telegram, Messages) is a cross-site navigation, and a
    Strict cookie was not sent — the page said "not paired". Every POST still needs the page's token and same-origin."""
    return (f"{COOKIE}={dev}.{secret}; Path=/; Max-Age={COOKIE_DAYS * 86400}; HttpOnly; Secure; SameSite=Lax")


RENEW_S = 86400                                     # the device cookie is sent again at most once a day


def _renew_due(dev: str) -> bool:
    """True once a day per paired device (recorded in devices.json): its cookie is then sent again with a fresh
    Max-Age, so a browser or app in use never reaches the 400 days and finds itself unpaired."""
    rec = devices().get(dev) or {}
    if time.time() - _stamp(rec.get("renewed") or rec.get("created", "")) < RENEW_S:
        return False
    with mailbox.device_lock(_store("devices.json").parent):
        ds = _read("devices.json")
        if dev in ds:
            ds[dev]["renewed"] = datetime.now().isoformat(timespec="seconds")
            _write("devices.json", ds)
    return True


def feedback_action(name: str, login: str, form: dict) -> tuple[str, dict | None]:
    """The thumbs on a reply, message or cycle (POST /feedback/<n>, and the apps' /app/v1/feedback/<n>): `op`
    rate, clear, send or unpend. (what to say, the rating it acted on); ValueError, in words, when it is refused."""
    from . import cycles, feedback, messages, web_chat
    with web_chat._inst_lock(name):
        op = form.get("op")
        item = None
        said = "Feedback kept."
        if op in ("clear", "send", "unpend"):
            item = next((r for r in feedback.items(name) if r["id"] == form.get("id")), None)
            if not item:
                raise ValueError("That rating is no longer current for this instance.")
            target = item["target"]
            form.update({"kind": "chat", "cid": target["chat"], "k": str(target["k"])}
                        if target["kind"] == "chat" else target)
        if op not in ("rate", "clear", "send", "unpend"):
            raise ValueError("Choose rate, clear, send or unpend.")
        if form.get("kind") == "chat":
            cid = form.get("cid", "")
            chat = web_chat.from_chat(name) if cid == web_chat.FROM else web_chat.load(cid)
            try:
                k = int(form.get("k", ""))
            except ValueError:
                raise ValueError("Choose an assistant reply in this chat.") from None
            if not chat or chat.get("instance") != name or not 0 <= k < len(chat.get("turns", [])):
                raise ValueError("That chat reply does not belong to this instance.")
            reply = chat["turns"][k]
            if reply.get("role") != "assistant":
                raise ValueError("Only an assistant reply can be rated.")
            target = {"kind": "chat", "chat": chat["id"], "k": k}
            text = reply.get("content", "")
        elif form.get("kind") == "message":
            reply = next((r for r in messages.history() if r.get("file") == form.get("file")
                          and r.get("from") == name and r.get("to") == "operator"), None)
            if not reply:
                raise ValueError("That logged message is not from this instance to the operator.")
            target = {"kind": "message", "file": reply["file"]}
            text = reply["text"]
        elif form.get("kind") == "cycle":
            reply = cycles.cycle(name, form.get("ts", ""))
            if not reply:
                raise ValueError("That cycle does not belong to this instance.")
            target = {"kind": "cycle", "ts": reply["ts"]}
            text = cycles.rating_text(reply)
        else:
            raise ValueError("Choose a chat reply, a logged message or a cycle.")
        withdrawn, previous = "", None
        if op == "rate":
            thumb, about = form.get("thumb", ""), form.get("about", "")
            feedback.validate_rating(target, thumb, about)
            previous = feedback.by_target(name).get(feedback.key(target))
        undo = previous if op == "rate" else item if op == "clear" else None
        if undo and undo.get("about") == "delivery":
            # The next-cycle path re-enters the instance lock. Call it before taking a chat lock.
            withdrawn = web_chat.withdraw_delivery_feedback(name, login, undo)
        # Serialize ratings/clears with the relay taking pending feedback.
        lock = web_chat._lock(target["chat"]) if target["kind"] == "chat" else web_chat._inst_lock(name)
        with lock:
            if item:
                item = next((r for r in feedback.items(name) if r["id"] == item["id"]), None)
                if not item:
                    raise ValueError("That rating is no longer current for this instance.")
            if item and target["kind"] == "chat" and not item["sent"]:
                chat = web_chat.load(target["chat"])
                if any(item["id"] in t.get("feedback", []) for t in chat["turns"]):
                    feedback.mark_sent(item["id"], "chat", chat["id"])
                    item = next(r for r in feedback.items(name) if r["id"] == item["id"])
            if op == "clear":
                feedback.clear(item["id"], login)
                said = "Feedback cleared." + (withdrawn if item.get("about") == "delivery" else
                                              " The message was already delivered." if item["sent"] else "")
            elif op == "rate":
                item = feedback.rate(name, login, target, thumb, form.get("reason", ""), reply["ts"], text, about)
                said += withdrawn
            elif op == "send":
                if item["sent"]:
                    raise ValueError("That feedback was already delivered.")
                chat = web_chat.load(target["chat"]) if target["kind"] == "chat" else None
                if chat and any(p["id"] == item["id"] for p in web_chat.pending_feedback(chat)):
                    raise ValueError("That feedback is already queued for your next message.")
                reason = form.get("reason", item["reason"])[:2000]
                if reason != item["reason"] and item.get("about") != "delivery":
                    item = feedback.rate(name, login, target, item["thumb"], reason, reply["ts"], text)
        if op == "rate" and about and previous and target["kind"] == "chat":
            # Its id stopped being current at rate(), so it cannot accompany a turn even before this cleanup.
            web_chat.unpend_feedback(name, previous)
        if op == "send":
            delivery = item
            if target["kind"] == "cycle":
                delivery = {**item, "cycle_kind": reply["kind"]}
                text = cycles.rating_text(reply, quote=True)
            said = web_chat.send_feedback(name, delivery, feedback.note(delivery, text))
        elif op == "unpend":
            if item.get("about") == "delivery":
                raise ValueError("That feedback is not pending in a chat.")
            web_chat.unpend_feedback(name, item)
            said = "Feedback kept; removed from your next message."
    return said, item


def _post(req: Request, dev: str) -> Response:
    if req.path in ("/archive/add", "/archive/folder", "/archive/change"):
        return _archive_post(req.path, req.form())
    if m := re.fullmatch(r"/(artifacts|docs)/([A-Za-z0-9_-]+)/seen", req.path):
        from . import app_api
        if m[2] not in _names():
            return app_api.error(404, "not_found", f"No instance named {m[2]}.")
        return app_api.page_seen_route(req, m[2], m[1])
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/suggest", req.path):
        from . import app_api
        if m[1] not in _names():
            return app_api.error(404, "not_found", f"No instance named {m[1]}.")
        return app_api.doc_suggest_route(req, m[1])
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/google", req.path):
        from . import app_api
        if m[1] not in _names():
            return app_api.error(404, "not_found", f"No instance named {m[1]}.")
        return app_api.doc_export_route(req, m[1], "google")
    if m := re.fullmatch(r"/i/([A-Za-z0-9_-]+)/deck(?:/(restore|google))?", req.path):
        from . import app_api
        if m[1] not in _names():
            return app_api.error(404, "not_found", f"No instance named {m[1]}.")
        return app_api.deck_route(req, m[1], m[2] or "")
    if m := re.fullmatch(r"/(?:receipts/([A-Za-z0-9_-]+)|chat/([A-Za-z0-9_-]+)/react)", req.path):
        from . import app_api
        name = m[1] or m[2]
        if name not in _names():
            return app_api.error(404, "not_found", f"No instance named {name}.")
        try:
            return (app_api._receipts if m[1] else app_api._react)(req, name)
        except app_api.Refusal as e:
            return e.response
    if req.path == "/seen":
        from . import web_seen
        form = req.form()
        name, key, last = (form.get(k, "") for k in ("inst", "key", "last"))
        if name not in _names():
            return _not_found(req.path)
        if not key or not last:
            return _html(400, web_pages.h("<p>inst, key and last are required.</p>"))
        try:
            count = int(form.get("count", "0"))
        except ValueError:
            count = -1
        if count < 0:
            return _html(400, web_pages.h("<p>count must be a nonnegative integer.</p>"))
        if not web_seen._seen_until(dev, name, key, last, count):
            return _not_found(req.path)
        return _html(200, web_pages.h("<p>Seen.</p>"))
    if req.path == "/unpair":
        unpair(dev)
        return _html(200, web_pages.h('<p>This browser is unpaired.</p>'))
    if m := re.fullmatch(r"/feedback/([A-Za-z0-9_-]+)", req.path):
        name = m[1]
        if name not in _names():
            return _not_found(req.path)
        try:
            from . import receipts
            form = req.form()
            said, item = feedback_action(name, (req.headers.get("tailscale-user-login") or "").lower(), form)
            if form.get("op") == "rate" and item:
                receipts.note(name, receipts.target_of(item["target"]), "web", "thumb")
        except ValueError as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said),
                     {"X-Feedback-Id": item["id"]} if item else {})
    if m := re.fullmatch(r"/bakeoffs/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/judge", req.path):
        from . import bakeoff
        b = bakeoff.load(m[1], m[2])
        if not b:
            return _not_found(req.path)
        f = req.form()
        try:
            x, y = int(f.get("x", "")), int(f.get("y", ""))
            if not (0 <= x < len(b["arms"]) and 0 <= y < len(b["arms"])) or x == y:
                raise ValueError
            bakeoff.operator_record(b, int(f.get("state", "")), (b["arms"][x]["label"], b["arms"][y]["label"]),
                                    f.get("choice", ""), f.get("note", ""),
                                    (req.headers.get("tailscale-user-login") or "").lower(),
                                    runs=f.get("runs", "") or "missing")
        except (ValueError, bakeoff.BakeoffError) as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e) or "Not a pair of this bake-off."))
        return _html(200, web_pages.h("<p>Saved.</p>"))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/answer", req.path):
        from . import app_api
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        try:
            picked = form.get("picked[]", [form["picked"]] if form.get("picked") else [])
            data = {**form, "picked": [int(i) for i in picked]}
        except ValueError:
            return _html(400, web_pages.h("<p>{t}</p>", t="picked must contain whole-number option indices"))
        data.pop("mail", None)
        if "mail_version" in form and data["picked"] in ([0], [1]):
            data["mail"] = {k: form.get(f"mail_{k}", "")
                            for k in ("version", "to", "cc", "bcc", "subject", "text")}
        try:
            result = app_api._answer_question(m[1], (req.headers.get("tailscale-user-login") or "").lower(),
                                              data, client="web", source="web",
                                              surface=surface.web(req.headers.get("user-agent", "")))
        except app_api.Refusal as e:
            error = json.loads(e.response.body)["error"]
            return _html(e.response.status, web_pages.h("<p>{t}</p>", t=error["message"]))
        return _html(200, web_pages.h("<p>{t}</p>", t=result["said"]))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/card", req.path):
        from . import app_api
        if m[1] not in _names():
            return _not_found(req.path)
        try:
            card = app_api._card_action(m[1], req.form())
        except app_api.Refusal as e:
            error = json.loads(e.response.body)["error"]
            return _html(e.response.status, web_pages.h("<p>{t}</p>", t=error["message"]))
        if req.form().get("op") == "artifact":
            return _html(200, web_pages.h("<p>Artifact created</p>"),
                         {"X-Shaft-Artifact": card["open"].rpartition("/")[2]})
        return _html(200, web_pages.h("<p>{t}</p>", t="Card closed" if card["state"] == "closed" else "Card reopened"))
    if m := re.match(r"^/chat/([A-Za-z0-9_-]+)/send$", req.path):
        from . import receipts, reply_links, web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        try:
            fields, files = web_chat.parse_multipart(req.headers.get("content-type", ""), req.body)
            # Next cycle (background=1): to the inbox, read in its next cycle
            send = (web_chat.background if fields.get("background") == "1" else
                    web_chat.queue if fields.get("queue") == "1" else web_chat.send)
            extra = {"retry_of": fields.get("retry_of", "")} if send is web_chat.send else {}
            if "looking" in fields:
                extra["looking"] = fields["looking"]
            if send is not web_chat.background:          # spoken: a turn of the chat, not the inbox
                extra["voice"] = fields.get("voice") == "1"
                extra["surface"] = surface.web(req.headers.get("user-agent", ""))
                if fields.get("cid"):
                    extra["cid"] = fields["cid"]
            else:            # the thread it was written in (the plain page names the thread it shows): answered there
                extra["cid"] = fields.get("cid") or fields.get("thread") or ""
            _, said = send(m[1], (req.headers.get("tailscale-user-login") or "").lower(),
                           fields.get("text", ""), files, mid=fields.get("mid", ""), **extra)
            target = receipts.reply_target(fields.get("in_reply_to"))
            if "file" in target:
                reply_links.record(m[1], target["file"], f"send:{m[1]}:{fields.get('mid') or secrets.token_hex(16)}",
                                   client="web")
            receipts.note(m[1], target, "web", "reply")
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/(uncycle|recycle)", req.path):
        from . import web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        login = (req.headers.get("tailscale-user-login") or "").lower()
        try:
            said = (web_chat.uncycle(m[1], login, mid=form.get("mid", ""), file=form.get("file", ""))
                    if m[2] == "uncycle" else
                    web_chat.recycle(m[1], login, form.get("text", ""), mid=form.get("mid", ""),
                                     file=form.get("file", "")))
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.fullmatch(r"/artifacts/([A-Za-z0-9_-]+)/pin", req.path):
        from . import order
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        on = form.get("pinned", "1") != "0"
        try:
            order.set_pin(m[1], form.get("slug", ""), on)
        except order.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except order.Refused as e:
            return _html(400, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t="Pinned to the sidebar." if on else "Unpinned."))
    if m := re.fullmatch(r"/artifacts/([A-Za-z0-9_-]+)/(state|message)", req.path):
        from . import app_api
        name, action = m.groups()
        if name not in _names():
            return app_api._json(404, {"error": f"No instance named {name}."})
        try:
            data = app_api._body(req)
            if action == "message":
                result = app_api.artifact_message(name, req.headers["tailscale-user-login"].lower(), data,
                                                  surface.web(req.headers.get("user-agent", "")))
            elif data.get("op") == "get":
                result = app_api.artifact_state(name, "GET", data, {})
            else:
                result = app_api.artifact_state(name, "POST", {}, data)
        except app_api.Refusal as e:
            err = json.loads(e.response.body)["error"]
            body = {"error": err["message"]}
            if action == "message":
                body["code"] = err["code"]
            return app_api._json(e.response.status, body)
        return app_api._json(200, result)
    if m := re.fullmatch(r"/artifacts/([A-Za-z0-9_-]+)/delete", req.path):
        from . import artifacts
        name = m[1]
        if name not in _names():
            return _not_found(req.path)
        slug = req.form().get("slug", "")
        try:
            deleted = artifacts.delete(name, slug)
        except artifacts.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except artifacts.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        login = (req.headers.get("tailscale-user-login") or "").lower()
        log(f"web {login}: operator deleted {name}'s artifact {slug}")
        return _html(200, web_pages.h("<p>{t} deleted.</p>", t=deleted["title"]))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/pin", req.path):
        from . import order
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        on = form.get("pinned", "1") != "0"
        try:
            order.set_thread_pin(m[1], form.get("cid", ""), on)
        except order.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except order.Refused as e:
            return _html(400, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t="Pinned to the top." if on else "Unpinned."))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/groups/(create|rename|move|delete|assign)", req.path):
        from . import thread_groups
        if m[1] not in _names():
            return _not_found(req.path)
        name, op, form = m[1], m[2], req.form()
        try:
            if op == "create":
                if "name" not in form:
                    return _html(400, web_pages.h("<p>name is required.</p>"))
                g = thread_groups.create(name, form["name"], cid=form.get("cid") or None)
                return _html(200, web_pages.h('<p data-group-id="{id}">Group “{title}” created.</p>',
                                              id=g["id"], title=g["name"]))
            if op == "rename":
                if not form.get("id") or "name" not in form:
                    return _html(400, web_pages.h("<p>id and name are required.</p>"))
                thread_groups.rename(name, form["id"], form["name"])
                return _html(200, web_pages.h("<p>Group renamed.</p>"))
            if op == "move":
                if not form.get("id") or "after" not in form:
                    return _html(400, web_pages.h("<p>id and after are required.</p>"))
                thread_groups.move(name, form["id"], form["after"] or None)
                return _html(200, web_pages.h("<p>Order saved.</p>"))
            if op == "delete":
                if not form.get("id"):
                    return _html(400, web_pages.h("<p>id is required.</p>"))
                thread_groups.delete(name, form["id"])
                return _html(200, web_pages.h("<p>Group deleted.</p>"))
            if not form.get("cid") or "group_id" not in form:
                return _html(400, web_pages.h("<p>cid and group_id are required.</p>"))
            gid = form["group_id"] or None
            thread_groups.assign(name, form["cid"], gid)
            return _html(200, web_pages.h("<p>{t}</p>", t="Moved to group." if gid else "Removed from group."))
        except thread_groups.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except thread_groups.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
    if m := re.fullmatch(
            r"/chat/([A-Za-z0-9_-]+)/groups/([^/]+)/context/(instructions|source|source-remove|file|decision|decision-edit|decision-remove)",
            req.path):
        from . import group_context, web_chat
        name, gid, op = m[1], urllib.parse.unquote(m[2]), m[3]
        if name not in _names():
            return _not_found(req.path)
        try:
            if op == "file":
                try:
                    _, files = web_chat.parse_multipart(req.headers.get("content-type", ""), req.body)
                except web_chat.Refused:
                    return _html(400, web_pages.h("<p>Expected a multipart form.</p>"))
                if len(files) != 1:
                    return _html(400, web_pages.h("<p>Upload one non-empty file.</p>"))
                filename, data = files[0]
                group_context.add_file(name, gid, filename, data)
                return _html(200, web_pages.h("<p>File uploaded.</p>"))
            form = req.form()
            if op == "instructions":
                if "text" not in form or "rev" not in form:
                    return _html(400, web_pages.h("<p>text and rev are required.</p>"))
                try:
                    rev = int(form["rev"])
                except ValueError:
                    rev = -1
                if rev < 0:
                    return _html(400, web_pages.h("<p>rev must be a nonnegative integer.</p>"))
                group_context.set_instructions(name, gid, form["text"], rev)
                new_rev = group_context.get(name, gid)["rev"]
                return _html(200, web_pages.h('<p data-rev="{rev}">Instructions saved.</p>', rev=new_rev),
                             {"X-Group-Context-Rev": str(new_rev)})
            if op == "source":
                if not form.get("kind") or "ref" not in form:
                    return _html(400, web_pages.h("<p>kind and ref are required.</p>"))
                group_context.add_source(name, gid, form["kind"], form["ref"], form.get("title", ""))
                return _html(200, web_pages.h("<p>Source added.</p>"))
            if op == "source-remove":
                if not form.get("id"):
                    return _html(400, web_pages.h("<p>id is required.</p>"))
                group_context.remove_source(name, gid, form["id"])
                return _html(200, web_pages.h("<p>Source removed.</p>"))
            if op == "decision":
                if "text" not in form:
                    return _html(400, web_pages.h("<p>text is required.</p>"))
                group_context.add_decision(name, gid, form["text"], cid=form.get("cid") or None)
                return _html(200, web_pages.h("<p>Decision confirmed.</p>"))
            if op == "decision-edit":
                if not form.get("id") or "text" not in form:
                    return _html(400, web_pages.h("<p>id and text are required.</p>"))
                group_context.edit_decision(name, gid, form["id"], form["text"])
                return _html(200, web_pages.h("<p>Decision saved.</p>"))
            if not form.get("id"):
                return _html(400, web_pages.h("<p>id is required.</p>"))
            group_context.remove_decision(name, gid, form["id"])
            return _html(200, web_pages.h("<p>Decision removed.</p>"))
        except group_context.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except group_context.Stale:
            return _html(409, web_pages.h(
                "<p>The instructions changed on another device. Reload to see them; your text is kept here.</p>"))
        except group_context.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/(move|sort)", req.path):
        from . import order
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        try:
            if m[2] == "sort":
                order.sort_threads_by_update(m[1])
            else:
                order.move_thread(m[1], form.get("id", ""), form.get("after") or None)
        except order.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except order.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t="Sorted by last update." if m[2] == "sort" else "Order saved."))
    if req.path == "/instances/move":
        from . import order
        form = req.form()
        try:
            moved = order.move_instance(form.get("name", ""), form.get("after") or None)
        except order.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h('<p data-rev="{rev}" data-ids="{ids}">Order saved.</p>',
                                      rev=moved["rev"], ids=json.dumps(moved["ids"])))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/(unqueue|requeue)", req.path):
        from . import web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        try:
            said = (web_chat.unqueue(m[1], form.get("mid", ""), cid=form.get("cid", "")) if m[2] == "unqueue" else
                    web_chat.requeue(m[1], form.get("mid", ""), form.get("text", ""), cid=form.get("cid", "")))
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.fullmatch(r"/chat/([A-Za-z0-9_-]+)/(new|rename)", req.path):
        from . import web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        try:
            if m[2] == "new":
                chat = web_chat.new_thread(m[1], (req.headers.get("tailscale-user-login") or "").lower(),
                                           title=form.get("title", ""), group=form.get("group_id") or None)
                return _html(200, web_pages.h('<p data-cid="{cid}"><a href="/i/{n}/chat?id={cid}">New thread</a></p>',
                                              cid=chat["id"], n=m[1]))
            said = web_chat.rename(m[1], form.get("cid", ""), form.get("title", ""))
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/(save|restore|suggestion|overwritten)", req.path):
        if m[1] not in _names():
            return _not_found(req.path)
        login, form = (req.headers.get("tailscale-user-login") or "").lower(), req.form()
        if m[2] == "save":
            return _save_doc(m[1], login, form)
        return _document_action(m[1], login, m[2], form)
    if m := re.match(r"^/docs/([A-Za-z0-9_-]+)/delete$", req.path):
        if m[1] not in _names():
            return _not_found(req.path)
        return _delete_doc(m[1], (req.headers.get("tailscale-user-login") or "").lower(), req.form())
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/favorite", req.path):
        if m[1] not in _names():
            return _not_found(req.path)
        return _favorite_doc(m[1], req.form())
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/pin", req.path):
        from . import order
        if m[1] not in _names():
            return _not_found(req.path)
        form = req.form()
        on = form.get("pinned", "1") != "0"
        try:
            order.set_doc_pin(m[1], form.get("path", ""), on)
        except order.Missing as e:
            return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
        except order.Refused as e:
            return _html(400, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, Html("<p>Pinned to the sidebar.</p>" if on else "<p>Unpinned from the sidebar.</p>"))
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/comment(?:/(edit|delete|send|state))?", req.path):
        if m[1] not in _names():
            return _not_found(req.path)
        return _comment(m[1], (req.headers.get("tailscale-user-login") or "").lower(), m[2], req.form(),
                        surface=surface.web(req.headers.get("user-agent", "")))
    if req.path in ("/push/subscribe", "/push/unsubscribe"):
        from . import webpush
        try:
            if req.path.endswith("unsubscribe"):
                webpush.unsubscribe(dev)
                return _html(200, web_pages.h("<p>Notifications off on this device</p>"))
            webpush.subscribe(dev, json.loads(req.body or b"{}"))
        except (webpush.PushError, ValueError) as e:
            return _html(409, web_pages.h("<p>refused: {e}</p>", e=str(e)))
        return _html(200, web_pages.h("<p>Notifications on: a reply that lands while SHAFT is closed, and a message "
                                      "an instance sends you here, show on this device</p>"))
    if m := re.match(r"^/chat/([A-Za-z0-9_-]+)/clear$", req.path):
        from . import web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        try:
            said = web_chat.clear(m[1], req.form().get("cid", ""))
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.match(r"^/chat/([A-Za-z0-9_-]+)/reopen$", req.path):
        from . import web_chat
        if m[1] not in _names():
            return _not_found(req.path)
        cid = req.form().get("cid", "")
        try:
            said = web_chat.reopen(m[1], cid)
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h('<p data-cid="{cid}"><a href="/i/{n}/chat?id={cid}">{t}</a></p>',
                                      cid=cid, n=m[1], t=said))
    if req.path in ("/action/chat-stop", "/action/chat-end"):
        from . import web_chat
        cid = req.form().get("cid", "")
        try:
            said = (web_chat.stop(cid) if req.path.endswith("stop")
                    else web_chat.end(cid, if_empty=req.form().get("if_empty") == "1"))
        except web_chat.Refused as e:
            return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
        return _html(200, web_pages.h("<p>{t}</p>", t=said))
    if m := re.match(r"^/preview/drive/([A-Za-z0-9_-]+)$", req.path):
        from . import opconfig, web_config
        if m[1] not in _names():
            return _not_found(req.path)
        old, _ = opconfig.drive(m[1])
        return _html(200, web_pages.h("{d}", d=web_config.drive_diff(old, req.form().get("text", ""))))
    if m := re.match(r"^/action/([a-z-]+)$", req.path):
        from . import dashboard, web_actions
        with _snap_lock:
            _snap["snap"] = None                     # the guards read the state as it is now, not a second ago
        try:
            status, text = web_actions.run(m[1], req.form(), overview(), _names(), list(dashboard.SERVICES))
        except (Exception, SystemExit) as e:         # say what broke, never a silent nothing
            log(f"web: action {m[1]} failed: {type(e).__name__}: {e}")
            status, text = 500, f"{m[1]} failed: {type(e).__name__}: {e}"
        with _snap_lock:
            _snap["snap"] = None                     # the next refresh shows what the action changed
        if status == 200 and req.headers.get("x-row") == "1":
            try:
                row = web_actions.saved_row(m[1], req.form())
            except (Exception, SystemExit) as e:
                log(f"web: saved row {m[1]} failed: {type(e).__name__}: {e}")
                return _html(200, web_pages.h("<p>{t}</p><p>Saved, but the row could not refresh. "
                                             "Reload before saving it again.</p>", t=text))
            return _html(200, web_pages.h("<p>{t}</p><template data-saved-row>{row}</template>", t=text, row=row),
                         {"X-Row": "1"})
        return _html(status, web_pages.h("<p>{t}</p>", t=text))
    return _html(404, web_pages.message_page("Not found", f"No action at {req.path}."))


# -- read-only pages (M1): each from the same panel reader as its TUI tab --------------------------------------------
INSTANCE_PAGE = re.compile(r"^/i/(?P<name>[A-Za-z0-9_-]+)(?:/(?P<tab>[a-z]+))?$")
TEXT_MAX = 200_000                                          # an attachment shown inline as text, at most
FILE_EXCLUSIONS = frozenset({"secrets", "config.env", ".git", "mail", "gdrive", "gchat", "messenger", ".browser"})
FILES_PER_PAGE = 200
FILE_MAX = 100 * 2**20            # a download is read whole into the web service: past this, a terminal copies it
IMAGE_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF87a", "image/gif"),
               (b"GIF89a", "image/gif"))


def _names() -> list[str]:
    from . import core, order
    return order.instances(core.instance_names())


def _instance_lists(names: list[str]) -> tuple[list[str], list[str]]:
    """Names in sidebar order, split into visible and individually paused."""
    from . import core
    visible, paused = [], []
    for name in names:
        (paused if core.paused_alone(name) else visible).append(name)
    return visible, paused


def _get(req: Request, csrf: str) -> Response | None:
    from . import dashboard, panel, web_views as v
    path, qs = req.path, req.query
    names = _names()
    if path == "/":                                  # chat first: the instance last talked to
        from . import core
        visible = [n for n in names if not core.paused_alone(n)]
        last = _last_chat(req)
        to = f"/i/{last}/chat" if last in visible else f"/i/{visible[0]}/chat" if visible else "/overview"
        return Response(302, b"", {"Location": to})
    if path in ("/calendar/proposals", "/fragment/calendar-proposals"):
        from . import calendar_proposals
        selected = qs.get("proposal", "")
        if not calendar_proposals.ID.fullmatch(selected):
            selected = ""
        rows = calendar_proposals.listing()
        if path == "/calendar/proposals":
            return _html(200, v.calendar_proposals_page(rows, names, csrf, selected))
        return _html(200, v.calendar_proposals_body(rows, selected))
    if path in ("/reminders", "/fragment/reminders"):
        from . import reminders
        selected = qs.get("reminder", "")
        if not reminders.ID.fullmatch(selected):
            selected = ""
        rows = reminders.listing(status="all", limit=sys.maxsize)
        if path == "/reminders":
            return _html(200, v.reminders_page(rows, names, csrf, selected))
        return _html(200, v.reminders_body(rows, selected))
    if path == "/archive":
        return _archive_page(qs, names, csrf)
    if path == "/archive/unsaved":
        return _archive_unsaved_page(qs, names, csrf)
    if path == "/overview":
        return _html(200, web_pages.overview_page(overview(), csrf))
    if path == "/fragment/overview":
        return _html(200, web_pages.overview(overview()))
    if path == "/fragment/changelog":
        from . import version
        return _html(200, web_pages.changelog_body(version.changelog()))
    if path == "/fragment/heartbeat":
        from . import heartbeat
        visible, _ = _instance_lists(names)
        return _html(200, web_pages.heartbeat_rows(heartbeat.summary(visible)["instances"]))
    if path == "/fragment/rail":
        current = qs.get("c", "")
        return _html(200, web_pages.rail(names, current, _rail_snapshot(), _rail_chats(names),
                                         _rail_thread(names, current, qs.get("t", ""))))
    if m := re.match(r"^/fragment/i/([A-Za-z0-9_-]+)/cycles-next$", path):
        if m[1] not in names:
            return None
        from . import cycles
        return _html(200, v.cycles_next(cycles.plan(m[1], dashboard.live_state(m[1]))))
    if m := re.match(r"^/fragment/i/([A-Za-z0-9_-]+)/live$", path):
        if m[1] not in names:
            return None
        return _html(200, v.instance_live(_live(m[1]), panel.instance_detail(m[1])))
    if m := re.fullmatch(r"/i/([A-Za-z0-9_-]+)/deck(?:/(image|versions|version|google))?", path):
        from . import app_api
        if m[1] not in names:
            return app_api.error(404, "not_found", f"No instance named {m[1]}.")
        return app_api.deck_route(req, m[1], m[2] or "")
    if m := re.fullmatch(r"/docs/([A-Za-z0-9_-]+)/(word|google)", path):
        from . import app_api
        if m[1] not in names:
            return app_api.error(404, "not_found", f"No instance named {m[1]}.")
        return app_api.doc_export_route(req, m[1], m[2])
    if m := re.fullmatch(r"/i/([A-Za-z0-9_-]+)/group/([^/]+)", path):
        name, gid = m[1], urllib.parse.unquote(m[2])
        if name not in names:
            return None
        return _group_context_page(name, gid, names, csrf)
    if m := INSTANCE_PAGE.match(path):
        name, tab = m["name"], m["tab"] or ""
        if name not in names:
            return None
        return _instance_page(name, tab, qs, names, csrf, doc_sort=_doc_sort(req),
                              req_dest=req.headers.get("sec-fetch-dest", ""))
    if m := re.match(r"^/fragment/from/([A-Za-z0-9_-]+)(/header)?$", path):
        if m[1] not in names:
            return None
        from . import web_chat
        if m[2]:
            past = web_chat.archived_chats(m[1])
            return _html(200, v.chat_header(m[1], dashboard.live_state(m[1]), None, past, from_feed=True))
        if qs.get("away"):                          # its page went hidden on this device: push From to it again
            web_chat.unwatch(m[1], req.device, _page_ms(qs.get("at")), cid="from")
            return Response(204, b"")
        at = _page_ms(req.headers.get("x-shaft-at"))   # as a thread's feed: watched while on screen, not when covered
        (web_chat.unwatch if req.headers.get("x-shaft-watching") == "0" else web_chat.watching)(
            m[1], req.device, at, cid="from")
        return _html(200, v.chat_fragment(web_chat.from_feed(m[1], whole=qs.get("all") == "1"), from_feed=True))
    if m := re.match(r"^/fragment/chat/([A-Za-z0-9_-]+)/header$", path):
        if m[1] not in names:
            return None
        from . import web_chat
        past = web_chat.archived_chats(m[1])
        if not qs.get("id"):                 # an older page of the instance's own chat: Main's header
            return _html(200, v.chat_header(m[1], dashboard.live_state(m[1]), None, past, from_feed=True))
        chat = web_chat.load(qs["id"])
        if not chat or chat.get("instance") != m[1]:
            return None
        read_only = chat.get("state") == "ended"
        return _html(200, v.chat_header(m[1], dashboard.live_state(m[1]), chat, past, read_only=read_only))
    if m := re.match(r"^/fragment/chat/([A-Za-z0-9_-]+)$", path):
        if m[1] not in names:
            return None
        from . import web_chat
        if qs.get("away"):                          # its page went hidden on this device: push to it again (W9)
            web_chat.unwatch(m[1], req.device, _page_ms(qs.get("at")), cid=qs.get("id"))
            return Response(204, b"")
        if not qs.get("id"):                 # an older page of the instance's own chat: Main's feed
            at = _page_ms(req.headers.get("x-shaft-at"))
            (web_chat.unwatch if req.headers.get("x-shaft-watching") == "0" else web_chat.watching)(
                m[1], req.device, at, cid="from")
            return _html(200, v.chat_fragment(web_chat.from_feed(m[1], whole=qs.get("all") == "1"), from_feed=True))
        chat = web_chat.load(qs["id"])
        if not chat or chat.get("instance") != m[1]:
            return None
        if chat.get("state") != "ended":
            # A covering sheet still polls the feed, but must not silence push. Stamp both paths so a late
            # poll sent before the sheet opened cannot restore watching (as with the page's away signal).
            at = _page_ms(req.headers.get("x-shaft-at"))
            if req.headers.get("x-shaft-watching") == "0":
                web_chat.unwatch(m[1], req.device, at, cid=(chat or {}).get("id"))
            else:
                web_chat.watching(m[1], req.device, at, cid=(chat or {}).get("id"))
        archived = bool(qs.get("id")) and bool(chat) and chat.get("state") == "ended"
        return _html(200, v.chat_fragment(web_chat.build(m[1], chat, _sent_during(m[1], chat, archived),
                                             archived=archived, whole=qs.get("all") == "1")))
    if m := re.match(r"^/fragment/chat/([A-Za-z0-9_-]+)/live$", path):
        # The running reply's activity, polled on its own (W12): it changes every second, and inside the feed it
        # changed the feed's ETag on every poll — the whole conversation rendered and sent again each 1.5 s.
        if m[1] not in names:
            return None
        from . import web_chat
        chat = web_chat.load(qs["id"]) if qs.get("id") else web_chat.shown(m[1])
        return _html(200, v.live_activity(chat if chat and chat.get("instance") == m[1] else None))
    if path == "/push/key":
        from . import webpush
        try:
            data = {"key": webpush.public_key()}
        except webpush.PushError as e:
            return Response(503, json.dumps({"error": str(e)}).encode(), {"Content-Type": "application/json"})
        return Response(200, json.dumps(data).encode(), {"Content-Type": "application/json"})
    if m := re.match(r"^/fragment/artifacts/([A-Za-z0-9_-]+)$", path):
        if m[1] not in names:
            return None
        return _html(200, _artifacts_part(m[1], qs.get("a", ""), "list" if qs.get("part") == "list" else "frame"))
    if m := re.match(r"^/fragment/doc/([A-Za-z0-9_-]+)$", path):
        if m[1] not in names:
            return None
        return _document(m[1], {**qs, "doc": qs.get("path", ""), "popout": "1"}, fragment=True)
    if m := re.match(r"^/fragment/docs/([A-Za-z0-9_-]+)$", path):
        if m[1] not in names:
            return None
        if qs.get("popout") == "1":
            return _document(m[1], qs, fragment=True)
        from . import web_chat
        chat = web_chat.load(qs["id"]) if qs.get("id") else web_chat.shown(m[1])
        if chat and chat.get("instance") != m[1]:
            return None
        archived = bool(qs.get("id")) and bool(chat) and chat.get("state") == "ended"
        return _html(200, _drawer_panel(m[1], chat, qs, _doc_sort(req), archived)[1])
    if m := re.match(r"^/chatfiles/(web-[a-f0-9]+)/(\d+)/(\d+)$", path):
        return _chat_file(m[1], int(m[2]), int(m[3]))
    if path in ("/experiments", "/fragment/experiments"):
        from . import web_experiments
        name = qs.get("i", "")
        if name not in names:
            name = next((n for n in names if web_experiments.has_results(n)), names[0] if names else "")
        live = v.experiments_live(web_experiments.cards(name) if name else [], name, names)
        if path == "/fragment/experiments":
            return _html(200, live)
        return _html(200, v.experiments_page(live, name, names, csrf))
    if path == "/bakeoffs":
        from . import bakeoff
        return _html(200, v.bakeoffs_page(bakeoff.saved(), names, csrf,
                                          {n: bakeoff.ranking(None, n) for n in bakeoff.judged_instances()}))
    if m := re.fullmatch(r"/bakeoffs/([A-Za-z0-9_-]+)/judge-all", path):   # every bake-off of it already judged
        from . import bakeoff
        mine = [s for s in bakeoff.saved() if s["name"] == m[1]]
        if not mine:
            return None
        bs = [b for s in mine if bakeoff.operator_path(s).exists() and (b := bakeoff.load(m[1], s["id"]))]
        nxt = bakeoff.operator_next(bs)
        if not nxt:
            return _html(200, v.bakeoff_judge_page(bs[0] if bs else {"name": m[1], "id": ""}, None, 0, [], names, csrf,
                                                   back="/bakeoffs"))
        b, i, pair, left = nxt
        return _html(200, v.bakeoff_judge_page(b, bakeoff.operator_case(b, i, pair), left, [], names, csrf,
                                               back="/bakeoffs"))
    if m := re.fullmatch(r"/bakeoffs/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)(/judge)?", path):
        from . import bakeoff
        b = bakeoff.load(m[1], m[2])
        if not b:
            return None
        if not m[3]:
            return _html(200, v.bakeoff_page(b, bakeoff.operator_summary(b), names, csrf, bakeoff.ranking(b)))
        raw = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query).get("vs", [])
        vs = sorted({int(x) for x in raw if re.fullmatch(r"[0-9]{1,3}", x) and 0 <= int(x) < len(b["arms"])}) \
            or list(range(len(b["arms"])))   # none ticked: every model
        nxt = bakeoff.operator_next([b], lambda _: [b["arms"][k]["label"] for k in vs])
        case = bakeoff.operator_case(b, nxt[1], nxt[2]) if nxt else None
        return _html(200, v.bakeoff_judge_page(b, case, nxt[3] if nxt else 0, vs, names, csrf))
    if path in ("/trials", "/fragment/trials"):
        only = qs.get("i", "")
        only = only if only in names else ""
        live = v.trials_live(panel.trials(only or None), panel.costs(days=1), only, panel.trial_progress, names)
        if path == "/fragment/trials":
            return _html(200, live)
        return _html(200, v.trials_page(live, only, names, csrf))
    if m := re.match(r"^/(fragment/)?trials/([A-Za-z0-9_-]+)/([^/]+)$", path):
        from . import trial
        if m[2] not in names:
            return None
        t = next((t for t in panel.trials(m[2]) if t.get("id") == urllib.parse.unquote(m[3])), None)
        if not t:
            return None
        text = trial.report(t)
        if m[1]:
            return _html(200, v.trial_report(text))
        return _html(200, v.trial_page(t, text, names, csrf))
    if path == "/messages":
        from . import messages
        ms = messages.history()
        people = sorted({p for x in ms for p in (x["from"], x["to"])})
        who = qs.get("who", "")
        return _html(200, v.messages_page(ms, who if who in people else "", people, names, csrf))
    if m := re.match(r"^/messages/([^/]+)$", path):
        msg = _message(urllib.parse.unquote(m[1]))
        if not msg:
            return None
        return _html(200, v.message_page(msg, _attachment_texts(msg), names, csrf))
    if m := re.match(r"^/files/([^/]+)/(\d+)$", path):
        return _file(urllib.parse.unquote(m[1]), int(m[2]))
    if path == "/costs":
        return _html(200, v.costs_page(panel.costs(days=7), names, csrf))
    if path in ("/settings", "/fragment/settings"):
        from . import actions, web_settings
        data = web_settings.listing()
        runs, busy = panel.scheduled_runs(), actions.busy_instances()
        if path == "/fragment/settings":
            return _html(200, web_settings.status(data["settings"], runs, busy))
        return _html(200, v.frame("Settings", web_settings.page_body(data, runs, busy), names, csrf,
                                  current="/settings"))
    if path in ("/services", "/fragment/services", "/fragment/services/log"):
        order = list(dashboard.SERVICES)
        from . import actions
        # The log fragment is its own poll: log_tail reads the last 8 KB, so a few seconds between refreshes is cheap.
        sel = qs.get("log") if qs.get("log") in order else order[0]
        if path == "/fragment/services/log":
            return _html(200, v.services_log(sel, panel.SERVICE_LOGS[sel], panel.log_tail(sel, 40)))
        live = v.services_live(panel.services_detail(), order, panel.scheduled_runs(), actions.busy_instances())
        if path == "/fragment/services":
            return _html(200, live)
        return _html(200, v.services_page(live, sel, panel.SERVICE_LOGS[sel], panel.log_tail(sel, 40), names, csrf))
    return None


def _page_ms(value: str | None) -> float | None:
    """A time the page stamped on a request (Date.now(), its own clock), or None."""
    try:
        return float(value) if value else None
    except ValueError:
        return None


class DocStale(Exception):
    """A document's save refused: it changed since the page read it (`changed`; on creating, it exists already), or
    the CLI refused the text. `sha`: what it has now; `diff`: what it has that the text sent has not ("" when there is
    nothing to compare: creating, or it is gone)."""

    def __init__(self, message: str, sha: str, diff: str, changed: bool):
        super().__init__(message)
        self.sha, self.diff, self.changed = sha, diff, changed


class DocRefused(Exception):
    """The CLI refused a document's deletion: its own words."""


def _doc_save_path(form: dict) -> str:
    from . import docs
    path = form.get("path", "").strip()
    if path and not path.endswith(".md"):
        path += ".md"
    folder = docs.folder(form.get("dir", ""))     # New document in a folder: it names the file inside that folder
    if folder and path:
        path = f"{folder}/{path}"
    return path


def _doc_save_refused(name: str, path: str, text: str, sha: str, last: str) -> DocStale:
    import difflib
    from . import docs
    now, now_sha = docs.read(name, path)
    diff = "\n".join(difflib.unified_diff(text.splitlines(), now.splitlines(), "yours", "now", lineterm="",
                                         n=1)) if now is not None and sha != "none" else ""
    return DocStale(last if last.startswith("refused") else f"refused: {last}", now_sha, diff, now_sha != sha)


def _set_doc(name: str, path: str, text: str, sha: str) -> tuple[bool, str]:
    import secrets as _secrets
    from . import actions, page_seen
    page_seen.baseline(name)
    tmp = SUP_DIR / "web" / f"doc-{_secrets.token_hex(6)}.md"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(text, encoding="utf-8")
    try:
        return actions.run_now(["docs", name, "set", path, "--file", str(tmp), "--expect-sha", sha], who="web")
    finally:
        tmp.unlink(missing_ok=True)


def _tell_doc_saved(name: str, login: str, path: str, old: str | None, text: str, form: dict, written,
                    *, autosave: bool = False) -> tuple[str, str, str]:
    from . import docs, page_seen, web_chat
    new_sha = docs.sha(text.encode())             # what was written — never read again: the instance may write next
    rel = docs._rel(path)
    page_seen.operator_saved(name, "docs", rel, new_sha)
    apns.refresh_widgets()
    if written:
        written()
    options = {"cid": form["cid"]} if form.get("cid") else {}
    if autosave:
        options["autosave"] = True
    try:
        said = web_chat.doc_saved(name, login, rel, old, text, new_sha, **options)
    except web_chat.Refused as e:                  # written: only telling the instance failed — say both
        said = f"saved, but {name} was not told yet: {e}"
    return said, rel, new_sha


def save_doc(name: str, login: str, form: dict, written=None) -> tuple[str, str, str]:
    """The operator's edit of a document (or a new one): through `shaft docs set` and its compare-and-set; then the
    instance hears of it (web_chat.doc_saved). (what to say, its path, its new sha). docs.Refused for a bad path or
    folder; DocStale with what the document has now that their text has not. `written`: called once the file is written,
    before the instance hears of it."""
    from . import docs
    path = _doc_save_path(form)
    text, sha = form.get("text", "").replace("\r\n", "\n").replace("\r", "\n"), form.get("sha", "")
    old, old_sha = docs.read(name, path)
    if old_sha != sha:          # stale already: and from here, the CLI's --expect-sha makes `old` what it replaces
        last = f"notes/docs/{path} changed since you looked" if sha != "none" else f"notes/docs/{path} exists already"
        raise _doc_save_refused(name, path, text, sha, last)
    ok, last = _set_doc(name, path, text, sha)
    if not ok:
        raise _doc_save_refused(name, path, text, sha, last)
    return _tell_doc_saved(name, login, path, old, text, form, written)


_AUTOSAVED_KEPT = 20                   # a document's last autosaves told apart from one sent again


def _autosaved_path(name: str) -> Path:
    from . import core
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return core.SUP_DIR / "web" / "doc-autosaves" / f"{name}.json"


def _autosaved(name: str) -> dict[str, list]:
    """The last autosaves in each document: [`save_id`, what it dropped], the newest last; null for one that was asked
    about before it came, and is not to go in any more. On disk, as the answer that
    never arrived may be the one a restart cut off. A row that is not one is skipped: it must not stop a save."""
    try:
        kept = json.loads(_autosaved_path(name).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(kept, dict):
        return {}
    return {path: [r for r in rows if isinstance(r, list) and len(r) == 2 and isinstance(r[1], list | None)]
            for path, rows in kept.items() if isinstance(rows, list)}


def _note_autosaved(name: str, path: str, save_id: str, dropped: list[str] | None) -> None:
    from . import order
    kept = _autosaved(name)
    kept[path] = [*kept.get(path, []), [save_id, dropped]][-_AUTOSAVED_KEPT:]
    try:
        order._write(_autosaved_path(name), kept)
    except OSError as e:
        if dropped is None:                    # said not to go in: only if that is kept
            raise
        # The document is saved: only one sent again could be merged twice.
        print(f"web: autosave of {name} not noted: {e}", file=sys.stderr)


def autosave_doc(name: str, login: str, form: dict, written=None) -> tuple[str, str, str, str, list[str]]:
    """Merge into an existing document, retrying the compare-and-set if the instance writes first. One sent again with
    its `save_id`, as its answer never arrived, is in already: merged twice, its words could be there twice. A `save_id` with `text` as
    `base` only asks whether that save is in (`form["known"]` says); one that is not never goes in, should it still come."""
    from . import core, docs
    path = docs._rel(_doc_save_path(form))
    with core.config_lock(_autosaved_path(name)):
        return _autosave_doc(name, login, form, path, written)


def _autosave_doc(name: str, login: str, form: dict, path: str, written) -> tuple[str, str, str, str, list[str]]:
    from . import docs
    base = form["base"].replace("\r\n", "\n")
    mine = form.get("text", "").replace("\r\n", "\n")
    save_id = form.get("save_id", "")
    for attempt in range(3):
        old, old_sha = docs.read(name, path)
        if old is None:
            raise _doc_save_refused(name, path, mine, old_sha, f"notes/docs/{path} is not there (any more)")
        if save_id:
            was = [dropped for i, dropped in _autosaved(name).get(path, []) if i == save_id]
            if mine == base:                   # only asks
                form["known"] = bool(was) and was[0] is not None
                if not was:
                    _note_autosaved(name, path, save_id, None)
            if was:
                return "saved", path, old_sha, old, was[0] or []
        if mine == base:
            return "saved", path, old_sha, old, []
        merged, dropped = docs.merge3(base, old.replace("\r\n", "\n"), mine)
        merged = merged.replace("\r", "\n")     # The CLI reads its input with universal newlines.
        if merged == old:
            if save_id:                        # in already, and still known if the document is put back meanwhile
                _note_autosaved(name, path, save_id, dropped)
            return "saved", path, old_sha, old, dropped
        ok, last = _set_doc(name, path, merged, old_sha)
        if ok:
            if save_id:
                _note_autosaved(name, path, save_id, dropped)
            said, rel, new_sha = _tell_doc_saved(name, login, path, old, merged, form, written, autosave=True)
            return said, rel, new_sha, merged, dropped
        if attempt == 2 or last != f"refused: notes/docs/{path} changed since you looked":
            raise _doc_save_refused(name, path, mine, old_sha, last)
    raise AssertionError("unreachable")


def restore_doc(name: str, login: str, form: dict) -> tuple[str, str, str]:
    """Put an earlier version of a document back: an ordinary save of its text over the version the page showed as
    current (`sha`; "none": the document is gone). As save_doc, and docs.Refused when the version is not kept."""
    from . import doc_history
    old = doc_history.version(name, form.get("path", ""), form.get("id"))
    return save_doc(name, login, {"path": old["path"], "text": old["text"], "sha": form.get("sha", ""),
                                  "cid": form.get("cid", "")})


def suggestion_action(name: str, login: str, action: str, doc: str, items: list, cid: str = "") -> tuple[str, list[str]]:
    """Accept or reject suggestions on a document, [{pid, n}]: (what to say, their threads). An accepted one is an
    ordinary save of the document with it in, so what the instance wrote meanwhile is never lost. doc_comments.Refused,
    docs.Refused or DocStale, in words; nothing is written then."""
    from . import doc_comments, docs, web_chat
    if action not in ("accept", "reject"):
        raise doc_comments.Refused("a suggestion is accepted or rejected")
    rel = docs._rel(doc)
    with doc_comments.decision_lock(name, rel):
        said, threads = _decide(name, login, action, rel, items, cid)
    web_chat._sync_copies(name, [rel])
    return said, threads


def _decide(name: str, login: str, action: str, rel: str, items: list, cid: str) -> tuple[str, list[str]]:
    from . import doc_comments, docs
    state = action + "ed"
    if action == "reject":
        return f"rejected · {name} hears of it with your next message", doc_comments.decide(name, rel, items, state)
    threads: list[str] = []
    for last in (False, True):                    # once more if the instance wrote it between the read and the save
        text, sha = docs.read(name, rel)
        if text is None:
            raise docs.Refused(f"notes/docs/{rel} is not there (any more)")
        new = doc_comments.accepted_text(name, rel, items, text)
        if new == text:                            # already in the file: a retry
            return "accepted", doc_comments.decide(name, rel, items, state)
        try:
            said, _, _ = save_doc(name, login, {"path": rel, "text": new, "sha": sha, "cid": cid},
                                  written=lambda: threads.extend(doc_comments.decide(name, rel, items, state)))
            return said.replace("saved · ", "accepted · ", 1), threads
        except DocStale as e:
            if last or not e.changed:
                raise
    raise AssertionError("unreachable")


def _save_doc(name: str, login: str, form: dict) -> Response:
    """save_doc for the documents panel. Refused: what the document has now that their text has not, with the sha it
    has now, so Save again replaces it with theirs, knowingly (Cancel takes it)."""
    from . import docs
    try:
        said, rel, new_sha = save_doc(name, login, form)
    except docs.Refused as e:
        return _html(409, web_pages.h("<p>refused: {e}</p>", e=str(e)))
    except DocStale as e:
        return _html(409, web_pages.h('<p>{l}</p>{d}', l=str(e),
                                      d=web_pages.h('<p>What it has now that your text has not. Your text is kept in '
                                                    'the box: Save again to replace it with yours, or Cancel to take '
                                                    'its version.</p><pre class="diff">{x}</pre>', x=e.diff) if e.diff else ""),
                     {"X-Doc-Sha": e.sha} if e.diff else {})
    return _html(200, web_pages.h("<p>{t}</p>", t=said), {"X-Doc": rel, "X-Doc-Sha": new_sha})


def _document_action(name: str, login: str, action: str, form: dict) -> Response:
    from . import doc_comments, docs, web_chat
    try:
        if action == "overwritten":
            web_chat.forget_saved_doc(name, login, docs._rel(form.get("path", "")), form.get("cid", ""))
            return _html(200, web_pages.h("<p>ignored</p>"))
        if action == "restore":
            try:
                vid = int(form.get("id", ""))
            except ValueError:
                raise docs.Refused("Invalid version number") from None
            said, rel, sha = restore_doc(name, login, {**form, "id": vid})
            return _html(200, web_pages.h("<p>{t}</p>", t=said), {"X-Doc": rel, "X-Doc-Sha": sha})
        try:
            items = json.loads(form.get("items", ""))
        except ValueError:
            raise doc_comments.Refused("Invalid suggestion list") from None
        said, _ = suggestion_action(name, login, form.get("action", ""), form.get("doc", ""),
                                    items, form.get("cid", ""))
    except DocStale as e:                          # the sha it has now: Restore again replaces it, knowingly
        again = action == "restore" and e.changed and e.sha != "none"
        return _html(409, web_pages.h("<p>{t}{more}</p>", t=str(e), more=": restore again to replace it, or go back to "
                                      "read it" if again else ""), {"X-Doc-Sha": e.sha} if again else {})
    except (docs.Refused, doc_comments.Refused, web_chat.Refused) as e:
        return _html(409, web_pages.h("<p>Refused: {t}</p>", t=str(e)))
    return _html(200, web_pages.h("<p>{t}</p>", t=said))


def delete_doc(name: str, login: str, form: dict) -> str:
    """Delete a document: the CLI owns the deletion and its compare-and-set, just as it owns a save. (what to say);
    docs.Refused when it is not there (any more), DocStale when it changed since the page read it, DocRefused when the
    CLI refused."""
    from . import actions, docs, page_seen, web_chat
    path, sha = docs._rel(form.get("path", "")), form.get("sha", "")
    old, now = docs.read(name, path)
    if old is None:
        raise docs.Refused(f"notes/docs/{path} is not there (any more)")
    if sha != now:
        raise DocStale(f"notes/docs/{path} changed since you looked", now, "", True)
    page_seen.baseline(name)
    ok, last = actions.run_now(["docs", name, "rm", path, "--expect-sha", sha], who="web")
    if not ok:
        raise DocRefused(last)
    apns.refresh_widgets()
    from . import doc_favorites, order
    page_seen.forget(name, "docs", path)
    doc_favorites.forget(name, path)
    order.forget_doc(name, path)
    docs.forget_title(name, path)
    try:
        return web_chat.doc_saved(name, login, path, old, None, "none", **({"cid": form["cid"]} if form.get("cid") else {}))
    except web_chat.Refused as e:
        return f"deleted, but {name} was not told yet: {e}"


def _delete_doc(name: str, login: str, form: dict) -> Response:
    from . import docs
    try:
        said = delete_doc(name, login, form)
    except DocRefused as e:
        return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
    except (docs.Refused, DocStale) as e:
        return _html(409, web_pages.h("<p>refused: {e}</p>", e=str(e)))
    return _html(200, web_pages.h("<p>{t}</p>", t=said))


def _favorite_doc(name: str, form: dict) -> Response:
    from . import doc_favorites, docs
    value = form.get("favorite")
    if value not in ("1", "0"):
        return _html(400, Html("<p>Favorite must be 1 or 0.</p>"))
    try:
        starred = doc_favorites.set_favorite(name, form.get("path", ""), value == "1")
    except doc_favorites.Missing as e:
        return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
    except docs.Refused as e:
        return _html(409, web_pages.h("<p>refused: {e}</p>", e=str(e)))
    return _html(200, Html("<p>Added to favorites.</p>" if starred else "<p>Removed from favorites.</p>"))


def comment_action(name: str, login: str, action: str | None, form: dict, *,
                   surface: dict | None = None) -> tuple[str, str, str | None]:
    """A document comment: a new thread or a reply (`action` None), or edit, delete, send
    or state. Return the status, comment thread id and public conversation id if sent."""
    from . import doc_comments, messages, web_chat
    pid, text = form.get("pid", ""), form.get("text", "")
    cid = form.get("cid", "")
    destination = None

    def send(when: str) -> tuple[str, str | None]:
        if when == "cycle":
            said = web_chat.send_comment_background(name, login, pid, cid=cid)
            note = messages.sent_mid(name, pid)
            return said, (note.get("thread") or web_chat.FROM) if note else None
        chat, said = web_chat.send_comment(name, login, pid, cid=cid, surface=surface)
        return said, chat.get("id")

    if action is None:
        if form.get("thread"):
            tid = doc_comments.reply(name, pid, form["thread"], text, "operator")
        else:
            try:
                anchor = json.loads(form["anchor"]) if form.get("anchor", "").strip() else None
            except ValueError:
                raise doc_comments.Refused("invalid anchor JSON") from None
            tid = doc_comments.add_thread(name, pid, form.get("doc", ""), anchor,
                                           form.get("sha", ""), text)
        if form.get("send") in ("1", "cycle"):     # cycle: for its next cycle
            try:
                said, destination = send(form["send"])
            except (doc_comments.Refused, web_chat.Refused) as e:
                said = f"saved, but not sent: {e}"
        else:                                 # sending syncs the copy too
            doc = doc_comments.get_post(name, pid)["doc"]
            web_chat._sync_copies(name, [doc])
            copy = "notes/artifact-comments/" if doc_comments.is_artifact(doc) else "notes/comments/"
            said = f"kept, not sent: {name} sees it in {copy} and answers it when you ask"
    elif action == "state":
        tid = form.get("thread", "")
        doc_comments.set_state(name, tid, form.get("state", ""))
        thread = next(t for t in doc_comments.threads(name) if t["id"] == tid)
        web_chat._sync_copies(name, [thread["doc"]])
        said = f"{tid}: {form['state']}"
    else:
        post = doc_comments.get_post(name, pid)
        tid = post["thread"]
        if action == "edit":
            doc_comments.edit(name, pid, text)
            web_chat._sync_copies(name, [post["doc"]])
            said = "comment edited"
        elif action == "delete":
            # An unsent suggestion can be deleted while the operator's acceptance is saving the document.
            with (doc_comments.decision_lock(name, post["doc"]) if post.get("suggestions") else contextlib.nullcontext()):
                doc_comments.delete(name, pid)
            web_chat._sync_copies(name, [post["doc"]])
            said = "comment deleted"
        else:
            said, destination = send(form.get("when", ""))
    return said, tid, web_chat.public_id(name, destination)


def _comment(name: str, login: str, action: str | None, form: dict, *, surface: dict | None = None) -> Response:
    from . import doc_comments, web_chat
    try:
        said, tid, chat = comment_action(name, login, action, form, surface=surface)
    except (doc_comments.Refused, web_chat.Refused) as e:
        return _html(409, web_pages.h("<p>refused: {e}</p>", e=str(e)))
    headers = {"X-Thread": tid}
    if chat:
        headers["X-Chat"] = chat
    return _html(200, web_pages.h("<p>{t}</p>", t=said), headers)


def _archive_post(path: str, form: dict) -> Response:
    from . import archive, docs
    try:
        if path in ("/archive/add", "/archive/folder"):
            name = form.get("instance", "")
            if name not in _names():
                return _not_found(path)
            if path == "/archive/add":
                archive.add(name, form.get("path", ""))
                said = "In the archive."
            else:
                keep = form.get("keep")
                if keep not in ("0", "1"):
                    return _html(400, Html("<p>Choose whether to keep the folder.</p>"))
                archive.keep_folder(name, form.get("folder", ""), keep == "1")
                said = "New documents will enter the archive." if keep == "1" else "New documents will no longer enter the archive."
        else:
            doc, action = form.get("id", ""), form.get("action", "")
            if action in ("trash", "untrash"):
                archive.trash(doc, action == "trash")
                said = "Moved to the trash." if action == "trash" else "Out of the trash."
            elif action == "delete":
                archive.purge(doc)
                said = "Deleted for good."
            elif action == "moved":
                archive.moved(doc, form.get("path", ""))
                said = "The archive follows the new file."
            else:
                return _html(400, Html("<p>Unknown archive action.</p>"))
    except archive.Unavailable as e:
        return _html(503, web_pages.h("<p>{t}</p>", t=str(e)))
    except archive.Missing as e:
        return _html(404, web_pages.h("<p>{t}</p>", t=str(e)))
    except (archive.Refused, docs.Refused) as e:
        return _html(409, web_pages.h("<p>{t}</p>", t=str(e)))
    return _html(200, web_pages.h("<p>{t}</p>", t=said))


def _archive_page(qs: dict, names: list[str], csrf: str) -> Response:
    from . import archive, archive_access, web_views as v
    status = 200
    try:
        if doc := qs.get("doc"):
            history = qs.get("history", "list")
            if history != "list" and not re.fullmatch(r"[0-9]{1,9}", history):
                status, body = 400, Html('<p class="bad">Invalid version number.</p>')
            else:
                shown = archive.read(doc)
                versions = archive.versions(doc)
                selected = archive.version(doc, int(history)) if history != "list" else None
                body = v.archive_document(shown, {"versions": versions, "version": selected})
        else:
            body = v.archive_listing(archive.listing(), archive_access.everyone())
    except archive.Unavailable as e:
        status, body = 503, web_pages.h('<p class="bad">{t}</p>', t=str(e))
    except archive.Missing as e:
        status, body = 404, web_pages.h('<p class="bad">{t}</p>', t=str(e))
    return _html(status, v.frame("Archive", web_pages.h("<h1>Archive</h1>{body}", body=body),
                                 names, csrf, current="/archive"))


def _archive_unsaved_page(qs: dict, names: list[str], csrf: str) -> Response:
    from . import archive, web_views as v
    name = qs.get("instance", "")
    if name not in names:
        return _not_found("/archive/unsaved")
    title = f"Delete {name}"
    status = 200
    try:
        unsaved = archive.unsaved(name)
    except archive.Refused as e:
        status = 503 if isinstance(e, archive.Unavailable) else 409
        body = web_pages.h('<p class="bad">{t}</p>', t=str(e))
    else:
        body = v.archive_unsaved(name, unsaved, archive.token(unsaved) if unsaved else "")
    return _html(status, v.frame(title, web_pages.h("<h1>{title}</h1>{body}", title=title, body=body),
                                 names, csrf, current="/archive"))


def _docs_panel(name: str, chat: dict | None, doc: str, thread: str = "", listing_only: bool = False,
                archived: bool = False, att: str = "", folder: str = "", sort: str = "", history: str = "",
                *, favorites_only: bool = False):
    """(the open document, the panel): the one asked for, else the last this chat changed (what it is writing shows as it
    writes it), else the list; listing_only (← Documents, ?list=1): the list, whatever this chat changed. With its
    comment threads, which are in the fragment so a comment alone changes its ETag.
    att (?att=<message file>/<index>): a text file the instance sent you instead, read-only (_attachment_preview).
    folder (?dir=, a subfolder of notes/docs/): the list shows that folder; asking for one is asking for the list."""
    from . import archive, doc_comments, doc_favorites, docs, page_seen, web_chat, web_views as v
    if att:
        return "", v.attachment_panel(name, *_attachment_preview(name, att))
    marked = v.in_chat(chat)
    problem, listing_only = "", listing_only or bool(folder) or favorites_only
    try:
        folder = docs.folder(folder)
    except docs.Refused as e:                     # a hand-made ?dir=: the top folder, saying why
        folder, problem = "", str(e)
    try:
        listing = page_seen.listing(name, "docs", docs.listing(name))
    except (Exception, SystemExit) as e:          # the documents never take the chat down with them: say what failed
        log(f"web: {name}'s documents: {type(e).__name__}: {e}")
        return doc, v.docs_panel(name, [], doc, None, "none", marked, "Could not read the documents.", archived=archived)
    if not doc and not listing_only:
        doc = next((d["path"] for d in listing if d["path"] in marked), "")
    text, sha = None, "none"
    if doc:
        try:
            doc = docs._rel(doc)
            text, sha = docs.read(name, doc)
        except docs.Refused as e:
            problem = str(e)
    try:
        threads = doc_comments.shown_threads(name, doc, sha) if doc and text is not None else []
        counts = doc_comments.open_counts(name)
    except (Exception, SystemExit) as e:          # comments never take the documents down with them
        log(f"web: {name}'s comments: {type(e).__name__}: {e}")
        threads, counts = [], {}
    versions = _document_versions(name, doc, text, sha, history) if not archived else None
    panel = v.docs_panel(name, listing, doc, text, sha, marked, problem,
                             ((chat or {}).get("saved_docs") or {}).get(doc), threads=threads, counts=counts,
                             thread=thread, archived=archived, folder=folder, sort=sort, favorites_only=favorites_only,
                             starred=set(doc_favorites.favorites(name)) if not doc else None,
                             chat_id=(chat or {}).get("id", "") if not web_chat.is_from(chat) else "", history=versions)
    if not archived and not problem and not history and (text is not None if doc else not favorites_only):
        try:
            if doc:
                control = v.archive_add_control(name, doc, archive.ids(name).get(doc))
            else:
                control = v.archive_folder_control(name, folder, folder in archive.folders(name))
        except (Exception, SystemExit) as e:          # nor the archive
            log(f"web: the archive: {type(e).__name__}: {e}")
        else:
            panel = web_pages.join([panel, control])
    return doc, panel


def _document_versions(name: str, doc: str, text: str | None, sha: str, history: str) -> dict | None:
    from . import doc_history, docs
    if text is None:
        return None
    if not history:
        doc_history.observe(name, {doc: sha})
        return None
    try:
        versions = doc_history.versions(name, doc)
        selected = None if history == "list" else doc_history.version(name, doc, int(history))
        return {"versions": versions, "version": selected}
    except ValueError:
        return {"problem": "Invalid version number"}
    except (docs.Refused, OSError) as e:
        return {"problem": f"Could not read the version history. {e}"}


LAST_CHAT = "shaft_last"                                     # the instance whose chat / opens


DOC_SORT = "shaft_docsort"                                  # the documents list's order (web_views.DOC_SORTS), set by web.js


def _cookie(req: Request, key: str) -> str:
    for part in (req.headers.get("cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == key:
            return v
    return ""


def _last_chat(req: Request) -> str:
    return _cookie(req, LAST_CHAT)


def _doc_sort(req: Request) -> str:
    """The documents list's order: ?sort= (a link followed without the script), else this browser's choice (the cookie
    web.js sets, so every tab and chat lists them the same way), else newest first."""
    from .web_views import doc_sort
    return doc_sort(req.query.get("sort") or _cookie(req, DOC_SORT))


def _next_cycle(name: str) -> str:
    """When the instance reads a message left for its next cycle; never fails the chat page."""
    from . import autonomy
    try:
        return autonomy.next_cycle(name)
    except (Exception, SystemExit) as e:          # noqa: BLE001 — a schedule it cannot read: the button still works
        log(f"web: could not tell {name}'s next cycle: {type(e).__name__}: {e}")
        return ""


def _live(name: str) -> dict:
    return next((i for i in _rail_snapshot()["instances"] if i["name"] == name), {})


def _artifact_listing(name: str) -> tuple[list[dict], Html]:
    from . import artifacts, page_seen
    try:
        return page_seen.listing(name, "artifacts", artifacts.listing(name)), Html("")
    except (Exception, SystemExit) as e:          # an unreadable folder is different from an empty one
        log(f"web: {name}'s artifacts: {type(e).__name__}: {e}")
        return [], web_pages.h('<p class="bad" role="status">Could not read the artifacts.</p>')


def _artifacts_part(name: str, chosen: str, part: str) -> Html:
    from . import web_views as v
    listing, problem = _artifact_listing(name)
    if problem:
        return problem
    if part == "list":
        return v.artifacts_list(name, listing, chosen)
    return v.artifact_frame(name, next((a for a in listing if a["slug"] == chosen), None), chosen)


def _drawer_panel(name: str, chat: dict | None, qs: dict, sort: str, archived: bool = False) -> tuple[str, Html]:
    from . import artifacts, doc_comments, web_views as v
    listing, problem = _artifact_listing(name)
    if "art" not in qs:
        doc, panel = _docs_panel(name, chat, qs.get("doc", ""), qs.get("thread", ""),
                                 listing_only=qs.get("list") == "1", archived=archived,
                                 att=qs.get("att", ""), folder=qs.get("dir", ""), sort=sort, history=qs.get("history", ""),
                                 favorites_only=qs.get("fav") == "1")
        return doc, v.join([v.drawer_switch(name, listing, False), panel])
    chosen = (listing[0]["slug"] if listing else "") if qs["art"] == "-" else qs["art"]
    if chosen and not artifacts.SLUG.fullmatch(chosen):
        return "", v.join([v.drawer_switch(name, listing, True), web_pages.h('<p class="bad">Invalid artifact name.</p>')])
    shown = next((a for a in listing if a["slug"] == chosen), None)
    threads = []
    if chosen and not archived:
        try:
            threads = doc_comments.shown_threads(name, f"notes/artifacts/{chosen}/", shown["version"] if shown else "")
        except (Exception, SystemExit) as e:
            log(f"web: {name}'s comments: {type(e).__name__}: {e}")
    return "", v.artifact_drawer(name, listing, chosen, shown, threads, qs.get("thread", ""), archived, problem)


def _document(name: str, qs: dict, csrf: str = "", *, fragment: bool = False) -> Response | None:
    """A document in its own window, using the drawer's document renderer and polling endpoint."""
    from . import doc_comments, docs, page_seen, web_chat, web_views as v
    page_seen.baseline(name)
    try:
        rel = docs._rel(qs.get("doc", ""))
    except docs.Refused as e:
        return _html(400, web_pages.message_page("Invalid document path", str(e)))
    cid = qs.get("cid") or "from"
    chat = web_chat.from_chat(name) if cid == "from" else web_chat.load(cid)
    if cid != "from" and (not chat or chat.get("instance") != name):
        return None
    archived = cid != "from" and chat.get("state") == "ended"
    problem = ""
    try:
        text, sha = docs.read(name, rel)
    except docs.Refused as e:
        text, sha, problem = None, "none", str(e)
    except OSError as e:
        log(f"web: {name}'s document {rel}: {type(e).__name__}: {e}")
        return _html(500, web_pages.message_page("Could not read the document", str(e)))
    history = qs.get("history", "") if not archived else ""
    threads = []
    if text is not None and not archived:
        try:
            threads = doc_comments.shown_threads(name, rel, sha)
        except (Exception, SystemExit) as e:
            log(f"web: {name}'s comments: {type(e).__name__}: {e}")
    title = docs.shown_title(name, rel)
    live = v._document_view(name, rel, text, sha, problem, too_big="too big to show" in problem,
                            saved=((chat or {}).get("saved_docs") or {}).get(rel), threads=threads,
                            archived=archived, chat_id=cid, popout=True, title=title,
                            history=_document_versions(name, rel, text, sha, history) if not archived else None)
    if fragment:
        return _html(200, live)
    url = f"/fragment/docs/{v.q(name)}?doc={v.q(rel)}&popout=1&cid={v.q(cid)}"
    if history:
        url += f"&history={v.q(history)}"
    chat_url = f"/i/{v.q(name)}/chat" + (f"?id={v.q(cid)}" if cid != "from" else "")
    body = v.h('<div id="docs" class="docpopout" data-doc-popout="{cid}" data-chat-url="{chat}" '
               'data-poll="{u}" data-every="1500" data-etag="{tag}" data-etag-url="{u}">{live}</div>',
               cid=cid, chat=chat_url, u=url, tag=web_pages.etag(live.encode()), live=live)
    return _html(200, web_pages.page(title, body, csrf=csrf))


def _artifact_kind_changed():
    return _html(409, '<p>The artifact changed kind.</p>'
                 '<script>parent.postMessage({shaft: "artifact-kind-changed"}, "*")</script>',
                 {"Content-Security-Policy": ARTIFACT_CSP})


_PRINT_SCRIPT = r"""window.addEventListener("message", async function receive(event) {
    const data = event.data;
    if (window.parent === window || event.source !== window.parent || data?.shaft !== "print" ||
        typeof data.html !== "string" || typeof data.title !== "string") return;
    window.removeEventListener("message", receive);
    // Drop refresh directives before the snapshot enters a browsing context.
    const root = new DOMParser().parseFromString(data.html, "text/html").documentElement;
    for (const el of root.querySelectorAll("script, meta[http-equiv]")) el.remove();
    document.open();
    // The response hash starts this shell. Even that script is blocked in the snapshot.
    document.write('<!doctype html><meta http-equiv="Content-Security-Policy" content="script-src \'none\'">');
    document.close();
    document.replaceChild(root, document.documentElement);
    document.title = data.title;
    const images = Array.from(document.images, img => {
        img.loading = "eager";
        return img.decode?.();
    });
    void document.body.offsetWidth;
    let timer;
    await Promise.race([
        Promise.allSettled([...images, document.fonts?.ready]),
        new Promise(resolve => { timer = setTimeout(resolve, 3000); }),
    ]);
    clearTimeout(timer);
    // document.open removes event listeners, so attach this one to the replacement document's window.
    window.addEventListener("afterprint", () => window.parent.postMessage({shaft: "printed"}, "*"), {once: true});
    window.print();
});"""
_PRINT_HASH = base64.b64encode(hashlib.sha256(_PRINT_SCRIPT.encode()).digest()).decode()
PRINT_POLICY = ("sandbox allow-scripts allow-modals; frame-ancestors 'self'; " +
                ARTIFACT_PAGE_POLICY.replace("script-src 'unsafe-inline'", f"script-src 'sha256-{_PRINT_HASH}'"))
_PRINT_SHELL = f'<!doctype html><title></title><script>{_PRINT_SCRIPT}</script>'


def _artifact(name: str, qs: dict, dest: str) -> Response:
    """An artifact's page, for the sandboxed frame of the artifacts tab: the instance's code, so it carries its own
    policy (artifacts.HEADER_POLICY, kept by _secured) — an opaque origin that loads and sends nothing. Only as a frame
    (Sec-Fetch-Dest): opened as a tab of its own it could navigate that tab anywhere; in the tab's frame, without
    allow-top-navigation, it cannot reach the page around it. A download is an attachment that the browser saves
    instead of rendering, so it can be requested with any destination."""
    if qs.get("print") == "1":
        if dest != "iframe":
            return Response(403, b"An artifact print view opens only in a frame.",
                            {"Content-Type": "text/plain; charset=utf-8"})
        return _html(200, _PRINT_SHELL, {"Content-Security-Policy": PRINT_POLICY})
    from . import artifacts, deck
    download = qs.get("download") == "1"
    if not download and dest != "iframe":
        return Response(403, b"An artifact opens in the Artifacts tab of its instance, never on its own.",
                        {"Content-Type": "text/plain; charset=utf-8"})
    expected = None if download else "deck" if qs.get("kind") == "deck" else "page"
    if "version" in qs and not download:
        if expected != "deck":
            return _artifact_kind_changed()
        from . import deck_history
        try:
            slug = artifacts.slug(qs.get("a", ""))
            state = deck_history.version(name, slug, qs["version"])
            return _html(200, deck.assemble(state), {"Content-Security-Policy": deck.header_policy()})
        except (artifacts.Refused, deck.Refused, OSError) as e:
            return Response(404, str(e).encode(), {"Content-Type": "text/plain; charset=utf-8",
                                                   "Content-Security-Policy": ARTIFACT_CSP})
    try:
        page = artifacts._page(name, qs.get("a", ""), expected)
        policy = (deck.header_policy() if page["kind"] == "deck" else
                  TEXT_ARTIFACT_CSP if page["source"] == artifacts.TEXT or page.get("word") else ARTIFACT_CSP)
    except (artifacts.KindChanged, deck.Missing):
        if not download:
            return _artifact_kind_changed()
        return Response(404, b"Deck missing.", {"Content-Type": "text/plain; charset=utf-8"})
    except artifacts.Refused as e:
        return Response(404, str(e).encode(), {"Content-Type": "text/plain; charset=utf-8"})
    headers = {"Content-Security-Policy": policy}
    if download:
        headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + urllib.parse.quote(page["slug"] + ".html", safe="")
    return _html(200, page["html"], headers)


def _group_context_page(name: str, gid: str, names: list[str], csrf: str) -> Response | None:
    from . import artifacts, docs, group_context, web_chat, web_views as v
    try:
        ctx = group_context.get(name, gid)
    except group_context.Missing:
        return None
    try:
        docs_list = docs.listing(name)
    except (Exception, SystemExit) as e:
        log(f"web: {name}'s documents: {type(e).__name__}: {e}")
        docs_list = []
    try:
        art_list = artifacts.listing(name)
    except (Exception, SystemExit) as e:
        log(f"web: {name}'s artifacts: {type(e).__name__}: {e}")
        art_list = []
    existing_threads = set()
    for d in ctx["decisions"]:
        origin = d.get("from")
        if origin and (cid := origin.get("cid")):
            chat = web_chat.load(cid)
            if chat and chat.get("instance") == name:
                existing_threads.add(cid)
    return _html(200, v.group_context_page(name, ctx, docs_list, art_list, existing_threads, names, csrf))


def _instance_page(name: str, tab: str, qs: dict, names: list[str], csrf: str,
                   doc_sort: str = "", req_dest: str = "") -> Response | None:
    from . import dashboard, panel, web_views as v
    from .core import instance_root, journal_entries
    if tab in ("files", "file"):
        return _instance_files(name, tab, qs, names, csrf)
    if tab == "doc":
        return _document(name, {**qs, "doc": qs.get("path", "")}, csrf)
    if tab == "artifacts":
        listing, problem = _artifact_listing(name)
        chosen = qs.get("a") or (listing[0]["slug"] if listing else "")
        shown = next((a for a in listing if a["slug"] == chosen), None)
        parts = {"list": problem or v.artifacts_list(name, listing, chosen),
                 "frame": problem or v.artifact_frame(name, shown, chosen)}
        return _html(200, v.artifacts_page(name, parts, chosen, names, csrf))
    if tab == "commitments":
        from . import web_commitments
        return _html(200, web_commitments.page(name, web_commitments.load(name), names, csrf))
    if tab == "artifact":
        return _artifact(name, qs, req_dest)
    if tab == "":
        return _html(200, v.instance_summary(name, panel.instance_detail(name), _live(name), names, csrf))
    if tab == "judge":
        js = panel.judgments(name)
        if ts := qs.get("ts"):
            j = next((j for j in js if j.get("episode_ts") == ts), None)
            return _html(200, v.judge_detail_page(name, j, names, csrf)) if j else None
        return _html(200, v.judge_page(name, js, panel.traits(name), names, csrf))
    if tab == "changes":
        return _html(200, v.changes_page(name, panel.instance_detail(name), panel.probation_events(name),
                                         panel.template_merges(name), names, csrf))
    if tab == "benchmarks":
        return _html(200, v.benchmarks_page(name, panel.battery_status(name), panel.evals(name),
                                            panel.surprise_summary(name), names, csrf))
    if tab == "journal":
        try:
            at = max(0, int(qs.get("at", "0")))
        except ValueError:
            at = 0
        return _html(200, v.journal_page(name, journal_entries(instance_root(name)), at, names, csrf))
    if tab == "activity":
        return _html(200, v.activity_page(name, activity(name), names, csrf))
    if tab == "chats":
        from . import web_chat
        past = web_chat.archived_chats(name)
        body = v.join([v.link(f"/i/{v.q(name)}/chat", "Back to the current chat"),
                       v.section("Archived threads", v.earlier_chats(name, past))])
        return _html(200, v.instance_frame(name, "chat", "Archived threads", body, names, csrf))
    if tab == "from":                  # From became Main, the instance's own page (2026-11-11): old links land there
        return Response(302, b"", {"Location": f"/i/{name}/chat" + ("?all=1" if qs.get("all") == "1" else "")})
    if tab == "chat":
        from . import app_api
        app_api.settle_files(name)
    if tab == "chat" and not qs.get("id"):     # the instance's own page: Main
        from . import web_chat
        past = web_chat.archived_chats(name)
        whole = qs.get("all") == "1"
        doc, panel = _drawer_panel(name, web_chat.from_chat(name), qs, doc_sort)
        return _html(200, v.from_page(name, web_chat.from_feed(name, whole=whole), past, dashboard.live_state(name), names, csrf,
                                      later=_next_cycle(name), whole=whole, panel=panel, doc=doc,
                                      att=qs.get("att", ""), folder=qs.get("dir", ""),
                                      art=qs.get("art"), thread=qs.get("thread", ""), history=qs.get("history", ""),
                                      sort=v.doc_sort(qs["sort"]) if qs.get("sort") else "",
                                      favorites_only=qs.get("fav") == "1",
                                      listing_only=qs.get("list") == "1" and not qs.get("doc")),
                     {"Set-Cookie": f"{LAST_CHAT}={name}; Path=/; Max-Age={COOKIE_DAYS * 86400}; Secure; SameSite=Strict"})
    if tab == "chat":
        from . import web_chat
        chat = web_chat.load(qs["id"])
        if chat and chat.get("instance") != name:
            return None
        past = web_chat.archived_chats(name)
        read_only = bool(qs.get("id")) and bool(chat) and chat.get("state") == "ended"
        doc, panel = _drawer_panel(name, chat, qs, doc_sort, read_only)
        return _html(200, v.chat_page(name, chat, _sent_during(name, chat, read_only), past, dashboard.live_state(name), names, csrf,
                                      read_only=read_only, selected=bool(qs.get("id")),
                                      panel=panel, doc=doc, att=qs.get("att", ""), folder=qs.get("dir", ""),
                                      art=qs.get("art"), thread=qs.get("thread", ""), history=qs.get("history", ""),
                                      sort=v.doc_sort(qs["sort"]) if qs.get("sort") else "",
                                      favorites_only=qs.get("fav") == "1",
                                      listing_only=qs.get("list") == "1" and not qs.get("doc"),
                                      whole=qs.get("all") == "1",
                                      later="" if read_only else _next_cycle(name)),
                     {"Set-Cookie": f"{LAST_CHAT}={name}; Path=/; Max-Age={COOKIE_DAYS * 86400}; Secure; SameSite=Strict"})
    if tab in ("config", "drive", "access"):
        from . import opconfig, web_config
        if tab == "config":
            body = web_pages.join([web_config.orders_panel(name),
                                   web_config.config_page(name, opconfig.fields(name), _config_history(name))])
        elif tab == "drive":
            text, sha = opconfig.drive(name)
            body = web_config.drive_page(name, text, sha, v.markdown(text) if text is not None else Html(""))
        else:
            body = web_config.access_page(name, web_config.access(name))
            if qs.get("google"):
                body = web_pages.h('<p role="status">{result}</p>{body}', result=qs["google"], body=body)
        return _html(200, v.instance_frame(name, tab, tab, body, names, csrf))
    if tab == "transcripts":
        from . import cycles
        if "ts" in qs:
            cycle = cycles.cycle(name, qs["ts"])
            return _html(200, v.cycle_page(name, cycle, names, csrf)) if cycle is not None else None
        filt = qs.get("f", "") if qs.get("f", "") in v.TX_FILTERS else ""
        if filt == "conversations":
            es = [e for e in panel.transcripts(name) if e["kind"] == "conversation"]
            return _html(200, v.transcripts_page(name, es, filt, panel.transcript_summary, dashboard.live_state(name), names, csrf))
        before = qs.get("before", "")
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", before):
                before = None
            else:
                datetime.strptime(before, "%Y-%m-%d")
        except ValueError:
            before = None
        filt = filt if filt in cycles.FILTERS else ""
        return _html(200, v.cycles_page(name, cycles.plan(name, dashboard.live_state(name)),
                                        cycles.days(name, before=before, limit=3, filt=filt), filt, names, csrf))
    if tab == "transcript":
        e = next((e for e in panel.transcripts(name) if e["id"] == qs.get("id")), None)
        if not e:
            return None
        thinking = qs.get("thinking") == "1"
        return _html(200, v.transcript_page(name, e, panel.transcript_lines(name, e, thinking), thinking, names, csrf))
    return None


def _rail_chats(names: list[str]) -> dict[str, dict]:
    """Each instance's rail entry (web_chat.summary), with its open threads (id, title, state: idle / replying /
    waiting, waiting's words, and `last`: when the instance last wrote in it, as the thread's feed computes it) and
    when it last wrote in its From feed (`from_last`): the browser's unread marks per thread compare these with what
    it saw in each feed (web.js markRail)."""
    from . import messages, order, reminder_threads, thread_groups, web_chat
    history = messages.history()
    out = {}
    for n in names:
        groups = thread_groups.groups(n)        # no instance lock: ending a thread holds it while the API answers
        chats = web_chat.threads(n)
        hand = order.hand_ordered(n)
        group_ids = {g["id"] for g in groups}
        reminder_ids = reminder_threads.thread_ids(n)
        threads = []
        for c in chats:
            if web_chat.empty_cowork(n, c):
                continue
            waiting = (c.get("reply") or {}).get("waiting") if c.get("state") == "replying" else None
            ev = c.get("event")
            gid = c.get("group_id")
            if gid not in group_ids:
                gid = None
            kind = "meeting" if ev else "reminder" if c["id"] in reminder_ids else "topic"
            threads.append({"id": c["id"], "title": web_chat.title(c), "waiting": waiting, "pinned": c["pinned"],
                            "movable": c["movable"],
                            "updated": c["updated"], "created": c.get("created", ""),
                            "state": "waiting" if waiting else "replying" if c.get("state") == "replying" else "idle",
                            "failed": web_chat.failed(c),
                            **({"event": ev} if ev else {}),
                            "kind": kind,
                            "group_id": gid,
                            "last": web_chat.last_from(c, web_chat.sent_during(n, c)) or ""})
        fc = web_chat.from_chat(n)               # a reply in From pulses its dot, as a thread's does
        waiting = (fc.get("reply") or {}).get("waiting") if fc and fc.get("state") == "replying" else None
        out[n] = {**web_chat.summary(n, history), "threads": threads, "groups": groups, "hand": hand, "from_last": web_chat.from_feed(n)["last"] or "",
                  "from_state": ("waiting" if waiting else "replying" if fc and fc.get("state") == "replying"
                                 else "idle"), "from_waiting": waiting, "from_failed": web_chat.failed(fc),
                  "notes": web_chat.pending_notes(n)}
    return out


def _rail_thread(names: list[str], current: str, thread: str) -> str:
    """The thread lit in the rail: the one the page named (?t=: an id, or "from"); on an instance's plain chat page
    (t=current), which follows its current thread, the one that page shows; none on its other pages."""
    from . import web_chat
    # the plain chat page of an older build ("current") is Main now
    return "from" if thread == "current" else thread


def _sent_during(name: str, chat: dict | None, archived: bool = False) -> list[dict]:
    """The messages a chat page shows over its span: web_chat.sent_during."""
    from . import web_chat
    return web_chat.sent_during(name, chat, archived)


def _chat_file(cid: str, k: int, j: int) -> Response | None:
    from . import web_chat
    chat = web_chat.load(cid)
    a = _chat_attachment(chat, k, j)
    return _serve_attachment(a, f"chat {cid} turn {k}") if a is not None else None


def _chat_attachment(chat: dict | None, k: int, j: int) -> dict | None:
    turns = (chat or {}).get("turns") or []
    atts = turns[k].get("attachments") or [] if 0 <= k < len(turns) else []
    return atts[j] if 0 <= j < len(atts) else None


def _config_history(name: str) -> list[str]:
    """The last commits that touched config.env: the operator's ("changed from outside") and the instance's runs."""
    from .core import git_wt, instance_root
    try:
        out = git_wt(instance_root(name), "log", "-n", "12", "--date=format:%Y-%m-%d %H:%M", "--format=%ad · %an · %s",
                     "--", "config.env", check=False)
    except (Exception, SystemExit) as e:          # the page still works without its history
        return [f"(no history: {e})"]
    return [l for l in out.stdout.splitlines() if l.strip()] if out.returncode == 0 else [f"(git log failed: {out.stderr.strip()})"]


def activity(name: str) -> dict:
    """What an instance does with its reach: its connections (egress log), the plugins it built, its scheduled jobs,
    its Python, browser and mind store — each from the reader its CLI command uses."""
    from datetime import date
    from . import browser, egress, jobs, mind, pyenv
    from .core import instance_root
    from .core import list_beneath, safe_read
    root = instance_root(name)
    plugins = []
    for plugin in list_beneath(root, "plugins"):   # read without following a link: shown on the operator's page
        try:
            text = safe_read(root, f"plugins/{plugin}/plugin.json", errors="replace")
        except (OSError, UnsafePath):
            continue
        try:
            spec = json.loads(text)
        except ValueError as e:
            spec = {"description": f"(plugin.json does not parse: {e})"}
        spec = spec if isinstance(spec, dict) else {}
        plugins.append({"name": plugin, "description": str(spec.get("description", ""))[:300],
                        "scheduled": "schedule" in spec})
    log_path = egress.log_path(name)
    return {"egress": egress.describe(egress.recent(log_path, 50)),
            "internet_today": egress.summary(egress.recent(log_path, 2000), date.today().isoformat()),
            "plugins": plugins, "jobs": jobs.describe(name), "python": pyenv.describe(root),
            "browser": browser.describe(root), "mind": mind.describe(name)}


def _message(file: str) -> dict | None:
    from . import messages
    return next((m for m in messages.history() if m["file"] == file), None)


def _files_path(name: str, raw: str) -> tuple[Path, Path] | None:
    from .core import instance_root, reserved

    rel = Path(raw)
    root = instance_root(name)
    if (rel.is_absolute() or ".." in rel.parts or "\0" in raw
            or FILE_EXCLUSIONS.intersection(p.casefold() for p in rel.parts)
            or reserved(root, rel.as_posix(), FILE_EXCLUSIONS)):   # by the folder itself, whatever its spelling
        return None
    return root, rel


def _files_unavailable() -> Response:
    return Response(403, b"This path is not available in Files.", {"Content-Type": "text/plain; charset=utf-8"})


def _files_error(raw: str, e: UnsafePath | OSError) -> Response:
    # in words, never the host's paths: a link, a missing file, a folder that cannot be read
    msg = str(e)
    why = ("it does not exist" if isinstance(e, FileNotFoundError) else
           "Permission denied" if isinstance(e, PermissionError) else
           "it is a link, or it leaves the instance's folder" if "is not a plain path below" in msg else
           msg if os.sep not in msg else msg.rsplit(": ", 1)[-1])    # open_beneath: "<root>: <strerror>"
    return Response(403, f"Cannot open {raw or 'this folder'}: {why}.".encode(),
                    {"Content-Type": "text/plain; charset=utf-8"})


def _instance_file(name: str, raw: str, *, open_text: bool = False) -> Response:
    from .core import open_beneath

    found = _files_path(name, raw)
    if found is None:
        return _files_unavailable()
    root, rel = found
    try:
        # Nonblocking prevents a named pipe from hanging before the regular-file check.
        fd = open_beneath(root, rel.parts, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise UnsafePath("Only regular files can be downloaded.")
            if st.st_size > FILE_MAX:
                return Response(413, (f"{rel.name} is {st.st_size / 2**20:.0f} MB, over the {FILE_MAX // 2**20} MB "
                                      "the web UI serves: copy it in a terminal.").encode(),
                                {"Content-Type": "text/plain; charset=utf-8"})
            data = f.read()
        inline = open_text and rel.suffix.lower() in TEXT_TYPES
        disposition = ("inline" if inline else "attachment") + "; filename*=UTF-8''"
        return Response(200, data, {
            "Content-Type": "text/plain; charset=utf-8" if inline else "application/octet-stream",
            "Content-Disposition": disposition + urllib.parse.quote(rel.name, safe="")})
    except (UnsafePath, OSError) as e:
        return _files_error(raw, e)


def _instance_files(name: str, tab: str, qs: dict, names: list[str], csrf: str) -> Response:
    """Browse or open below an instance with the attachment reader's no-follow descriptor walk."""
    from .core import open_beneath
    from . import web_views as v
    raw = qs.get("path", "")
    if tab == "file":
        return _instance_file(name, raw, open_text=qs.get("open") == "1")
    found = _files_path(name, raw)
    if found is None:
        return _files_unavailable()
    root, rel = found
    try:
        fd = (open_beneath(root, rel.parts, os.O_RDONLY | os.O_DIRECTORY) if rel.parts
              else os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        entries = []
        try:
            with os.scandir(fd) as scan:
                for entry in scan:
                    if entry.name.casefold() in FILE_EXCLUSIONS or entry.is_symlink():
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:             # removed while the directory was being listed
                        continue
                    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                        continue
                    entries.append({"name": entry.name, "directory": stat.S_ISDIR(st.st_mode),
                                    "bytes": st.st_size, "mtime": st.st_mtime,
                                    "text": Path(entry.name).suffix.lower() in TEXT_TYPES})
        finally:
            os.close(fd)
    except (UnsafePath, OSError) as e:
        return _files_error(raw, e)
    entries.sort(key=lambda e: (not e["directory"], e["name"].casefold(), e["name"]))
    try:
        page = max(1, int(qs.get("page", "1")))
    except ValueError:
        page = 1
    page = min(page, max(1, (len(entries) + FILES_PER_PAGE - 1) // FILES_PER_PAGE))
    start = (page - 1) * FILES_PER_PAGE
    return _html(200, v.files_page(name, rel.parts, entries[start:start + FILES_PER_PAGE], len(entries),
                                   page, FILES_PER_PAGE, names, csrf))


def _attachment_root(path: Path) -> tuple[Path, Path]:
    """(the folder an attachment_path() is below, the rest): the folder open_beneath starts from."""
    from .core import INSTANCES
    for base in (INSTANCES.resolve(), (SUP_DIR / "operator-inbox" / "attachments").resolve(),
                 (SUP_DIR / "screen-captures").resolve()):
        try:
            rest = path.relative_to(base)
        except ValueError:
            continue
        return (base / rest.parts[0], Path(*rest.parts[1:])) if base == INSTANCES.resolve() else (base, rest)
    raise UnsafePath(f"{path} is below no attachment folder")


def attachment_path(a: dict) -> Path | None:
    """Where a message's attachment is, if it is a file inside an instance's folder or the operator's inbox
    attachments, reached without following any link below that folder; None otherwise. Only paths a message names
    are ever served (a file an instance wrote never runs as a page)."""
    from .core import INSTANCES
    rel = Path(str(a.get("path", "")))
    if ".." in rel.parts:
        return None
    if rel.is_absolute():               # store_attachments' fallback when the folder is not under the project
        bases = [(b, prefix) for d, prefix in ((INSTANCES, "instances"), (SUP_DIR / "operator-inbox" / "attachments",
                                                                         ".supervisor/operator-inbox/attachments"))
                 for b in (d, d.resolve())]    # both spellings (/var and /private/var): links below are checked later
        for base, prefix in bases:
            try:
                rel = Path(prefix) / rel.relative_to(base)
                break
            except ValueError:
                continue
        else:
            return None
    if rel.parts[:2] == (".supervisor", "screen-captures"):   # what an instance looked at (screen.py): not its to write
        base, rest = SUP_DIR / "screen-captures", Path(*rel.parts[2:])
    elif rel.parts[:1] == (".supervisor",):                  # the supervisor's folder, wherever SUP_DIR points
        base, rest = SUP_DIR / "operator-inbox" / "attachments", Path(*rel.parts[1:])
        if rest.parts[:2] != ("operator-inbox", "attachments"):
            return None
        rest = Path(*rest.parts[2:])
    elif rel.parts[:1] == ("instances",):
        base, rest = INSTANCES, Path(*rel.parts[1:])
    else:
        return None
    if not rest.parts:
        return None
    real_base = base.resolve()
    path = real_base / rest
    try:
        if path.resolve() != path or not path.is_file():   # a link anywhere below the folder: refused
            return None
    except OSError:
        return None
    return path


def _attachment_texts(m: dict) -> dict:
    out = {}
    for k, a in enumerate(m.get("attachments") or []):
        if not a.get("name", "").lower().endswith(TEXT_TYPES) or a.get("bytes", 0) > TEXT_MAX:
            continue
        path = attachment_path(a)
        if path is None:
            continue
        try:   # opened with no link followed, as the preview reads it: nothing swapped in after attachment_path
            root, rest = _attachment_root(path)
            out[k] = read_beneath(root, rest.parts, TEXT_MAX).decode("utf-8")
        except (OSError, UnsafePath, ValueError):
            continue
    return out


def _attachment_preview(name: str, att: str) -> tuple[str, str, str | None, str]:
    """(its file name, its download URL, its text or None, why there is none) for ?att=<message file>/<index>: only a
    text file one of `name`'s own messages carries, read as /files/ serves it (no link followed), at most TEXT_MAX."""
    file, _, k = att.rpartition("/")
    m = _message(file) if k.isdigit() else None
    atts = (m or {}).get("attachments") or []
    if not m or m.get("from") != name or not int(k) < len(atts):
        return "", "", None, f"{name} sent you no such attachment."
    a = atts[int(k)]
    file_name, url = a.get("name") or f"attachment {k}", f"/files/{urllib.parse.quote(file, safe='')}/{k}"
    if not file_name.lower().endswith(TEXT_TYPES):
        return file_name, url, None, f"{file_name} is not a text file: download it to open it."
    path = attachment_path(a)
    if path is None:
        log(f"web refused to preview an attachment of message {file}: {a.get('path')!r} is not a plain file in an "
            "instance's folder or the operator's inbox")
        return file_name, "", None, f"{file_name} is not there (any more)."
    root, rest = _attachment_root(path)
    try:
        data = read_beneath(root, rest.parts, TEXT_MAX)
    except ValueError as e:
        return file_name, url, None, f"{file_name} is too big to show here ({e}): download it to read it."
    except (UnsafePath, OSError) as e:
        log(f"web refused to preview an attachment of message {file}: {e}")
        return file_name, "", None, f"{file_name} cannot be read here (the reason is in supervisor.log)."
    try:
        return file_name, url, data.decode("utf-8"), ""
    except UnicodeDecodeError:
        return file_name, url, None, f"{file_name} is not UTF-8 text: download it to open it."


def _image_type(data: bytes) -> str | None:
    for magic, ctype in IMAGE_MAGIC:
        if data.startswith(magic):
            return ctype
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


def _file(file: str, k: int) -> Response | None:
    m = _message(file)
    a = _message_attachment(m, k)
    return _serve_attachment(a, f"message {file}") if a is not None else None


def _message_attachment(m: dict | None, k: int) -> dict | None:
    atts = (m or {}).get("attachments") or []
    return atts[k] if 0 <= k < len(atts) else None


def _read_attachment(a: dict, where: str, limit: int | None = None) -> tuple[str, bytes] | None:
    path = attachment_path(a)
    if path is None:
        log(f"web refused to serve an attachment of {where}: {a.get('path')!r} is not a plain file in an instance's "
            "folder or the operator's inbox")
        return None
    root, rest = _attachment_root(path)
    try:                                          # opened with no link followed: nothing swapped in after the check
        data = read_beneath(root, rest.parts, limit)
    except (UnsafePath, OSError) as e:
        log(f"web refused to serve an attachment of {where}: {e}")
        return None
    return a.get("name") or path.name, data


def _serve_attachment(a: dict, where: str) -> Response | None:
    found = _read_attachment(a, where)
    if found is None:
        return None
    name, data = found
    disposition = "attachment; filename*=UTF-8''" + urllib.parse.quote(name, safe="")
    if ctype := _image_type(data):
        return Response(200, data, {"Content-Type": ctype, "Content-Disposition": disposition.replace(
            "attachment", "inline", 1)})
    return Response(200, data, {"Content-Type": "application/octet-stream", "Content-Disposition": disposition})


# -- the server ------------------------------------------------------------------------------------------------------
COMPRESS_MIN = 1400            # bytes: what fits one packet gains nothing
COMPRESS_TYPES = ("application/json", "application/javascript", "application/manifest+json", "image/svg+xml", "text/")


def _compress(r: Response, accepts: str) -> None:
    """Gzip a whole text answer for a client that takes it: a phone on a mobile network waits for the bytes (a chat's
    feed is 150 kB, 40 compressed). A stream stays as it is written; its pieces must leave at once."""
    if r.stream is not None or r.status != 200 or len(r.body) < COMPRESS_MIN or "Content-Encoding" in r.headers:
        return
    if not str(r.headers.get("Content-Type", "")).startswith(COMPRESS_TYPES):
        return
    if not any(re.fullmatch(r"\s*gzip\s*(;\s*q=(1(\.0*)?|0\.0*[1-9]\d*))?\s*", one) for one in accepts.split(",")):
        return
    r.body = gzip.compress(r.body, compresslevel=4, mtime=0)
    r.headers["Content-Encoding"] = "gzip"
    r.headers["Vary"] = "Accept-Encoding"


class Handler(BaseHTTPRequestHandler):
    server_version = "shaft-web"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _serve(self, method: str) -> None:
        from . import meetings
        from .messages import ATTACH_MAX_BYTES, ATTACH_MAX_TOTAL
        sends = self.path.startswith("/chat/") or re.match(
            r"/app/v1/(chat/[^/?]+/(?:send|marked)|threads/[^/?]+/groups/[^/?]+/context/file)(\?|$)", self.path)
        limit = ATTACH_MAX_TOTAL + DEFAULT_BODY_LIMIT if sends else DEFAULT_BODY_LIMIT   # files go with a chat
        if method == "POST" and re.fullmatch(r"/(?:app/v1/)?docs/[A-Za-z0-9_-]+/suggest", self.path.partition("?")[0]):
            from .doc_comments import MAX_OPERATOR_SUGGESTIONS, MAX_TEXT
            # Two texts and an anchor per item. JSON can use 12 bytes for one escaped character.
            limit = MAX_OPERATOR_SUGGESTIONS * ((2 * MAX_TEXT + 2064) * 12 + 512)
        if method == "POST" and re.fullmatch(
                r"/(?:app/v1/artifacts|i)/[A-Za-z0-9_-]+/deck(?:/google)?", self.path.partition("?")[0]):
            from .gslides import BODY_LIMIT
            limit = BODY_LIMIT
        # a tab's text or image, a screen capture: base64 JPEGs pass 1 MB
        browser_answer = method == "POST" and self.path.partition("?")[0] in ("/app/v1/browser/answer",
                                                                            "/app/v1/screen/answer",
                                                                            "/app/v1/mac-commands/answer")
        if browser_answer:
            from .tabs import BODY_LIMIT
            limit = BODY_LIMIT
        if method == "POST" and self.path.partition("?")[0] == "/app/v1/mac-commands/answer":   # what a command printed
            from .mac_commands import BODY_LIMIT
            limit = BODY_LIMIT
        if method == "POST" and self.path.partition("?")[0] == "/app/v1/transcribe":   # a dictated clip
            from .app_api import TRANSCRIBE_LIMIT
            limit = TRANSCRIBE_LIMIT
        chunk = method == "PUT" and re.fullmatch("/app/v1" + meetings.CHUNK_ROUTE, self.path.partition("?")[0])
        photo = method == "PUT" and re.fullmatch(r"/app/v1/chat/[A-Za-z0-9_-]+/photo-original",
                                                 self.path.partition("?")[0])
        if photo:
            limit = ATTACH_MAX_BYTES
        raw_length = self.headers.get("Content-Length")
        if chunk:
            limit = meetings.MAX_CHUNK_SIZE + 65_536
            # The route reads the stream after authentication. Close even if it refuses before reading.
            self.close_connection = True
        if (chunk or browser_answer or photo) and (self.headers.get("Transfer-Encoding") is not None
                                                   or len(self.headers.get_all("Content-Length", [])) != 1
                                                   or not re.fullmatch(r"[0-9]{1,20}", raw_length or "")):
            from . import app_api
            subject = "A chunk" if chunk else "A photo original" if photo else "An answer"
            r = _secured(app_api.error(400, "bad_request", f"{subject} needs one valid Content-Length header."))
            if browser_answer or photo:
                r.headers["Connection"] = "close"
                self.close_connection = True
        elif (length := int(raw_length or 0)) > limit:
            # Plain text, as a refusal the page shows: send_error's own HTML page landed whole in the document view
            # (W15, review 2026-10-24); the apps get their JSON error. The body is never read, so the connection
            # closes after it.
            said = f"Too large: at most {limit // 1_000_000} MB can be sent at once."
            if self.path.startswith("/app/v1/"):
                from . import app_api
                r = _secured(app_api.error(413, "too_large", said))
            else:
                r = _secured(Response(413, said.encode(), {"Content-Type": "text/plain; charset=utf-8"}))
            r.headers["Connection"] = "close"
            self.close_connection = True
        elif chunk:
            req = Request(method, self.path, dict(self.headers.items()))
            req.body_stream = (self.rfile, length)
            r = respond(req)
        else:
            body = self.rfile.read(length) if length else b""
            req = Request(method, self.path, dict(self.headers.items()), body)
            if req.path == "/app/v1/speech":
                req.client_gone = lambda: _client_gone(self.connection)
            if photo and len(body) < length:
                # The connection dropped: half a photo still looks like one, and once stored it would stay. The app
                # sends it again after a 408.
                from . import app_api
                r = _secured(app_api.error(408, "incomplete", "The photo original arrived incomplete."))
                self.close_connection = True
            else:
                r = respond(req)
        if chunk:
            r.headers["Connection"] = "close"
        _compress(r, self.headers.get("Accept-Encoding", ""))
        chunked_audio = r.stream is not None and r.headers.get("Content-Type") == "audio/pcm"
        if chunked_audio:
            self.protocol_version = "HTTP/1.1"
        try:
            self.send_response(r.status)
            for k, v in r.headers.items():
                for one in v if isinstance(v, list) else [v]:
                    self.send_header(k, one)
            if r.stream is not None:
                if r.stall_s:
                    self.connection.settimeout(r.stall_s)
                self._pour(r.stream, chunked=chunked_audio)
                return
            self.send_header("Content-Length", str(len(r.body)))
            self.end_headers()
            self.wfile.write(r.body)
            if r._after_send is not None:
                self.wfile.flush()
        finally:
            if r._after_send is not None:
                r._after_send()

    def _pour(self, stream: Iterator[bytes], *, chunked: bool = False) -> None:
        """Write a streamed response piece by piece, flushed each time, on this request's own thread (the server is a
        LocalServer: other requests go on meanwhile). It ends when the stream does or the client leaves: a
        write that fails, or a socket the client closed (readable with nothing to read) — then the stream is closed,
        so its `finally` runs at once."""
        from .speech import Unavailable
        self.close_connection = True
        self.send_header("Connection", "close")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        try:
            self.end_headers()
            self.wfile.flush()
            for piece in stream:
                if piece:
                    self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n" if chunked else piece)
                    self.wfile.flush()
                if _client_gone(self.connection):
                    break
            else:
                if chunked:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
        except Unavailable:             # synthesis broke off: a chunk no client accepts, for URLSession takes a stream
            with contextlib.suppress(OSError):          # that only lacks its last chunk for a whole one
                self.wfile.write(b"!\r\n")
                self.wfile.flush()
        except OSError:                           # BrokenPipeError, ConnectionResetError: it left mid-write
            pass
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def do_PUT(self):
        if self.path.startswith("/app/v1/"):
            self._serve("PUT")
        else:
            self.send_error(501, "Unsupported method ('PUT')")

    def do_DELETE(self):                          # the apps' DELETE /app/v1/push/register
        self._serve("DELETE")


def _client_gone(sock) -> bool:
    """The client closed its end: the socket reads as ready with nothing in it. A streamed response's client sends
    nothing after its request, so anything readable is the close (or a reset)."""
    import select
    try:
        ready, _, _ = select.select([sock], [], [], 0)
        return bool(ready) and sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def serve() -> int:
    reachable = set(LLM_PORTS) | {EMBED_PORT}
    if PORT in reachable:
        print(f"SHAFT_WEB_PORT={PORT} is a port every run may reach ({sorted(reachable)}): choose another")
        return 2
    if not allowed_logins():
        print("no SHAFT_API_LOGINS — run: shaft api on (it records your tailnet login), or shaft api on --local")
        return 2
    from . import archive, page_draw, web_chat
    from .version import record_service
    archive.clear_exports()                      # a download the previous web server was making
    page_draw.clear_left()                       # a page it was reading for a widget
    web_chat.reap()                              # replies the previous web server was relaying are over
    record_service("web", {"port": PORT, "https_port": HTTPS_PORT})
    from . import web_alerts
    web_alerts.start()                           # the instances' messages routed to the web: pushed (channel.py)
    from . import event_threads, reminder_threads
    event_threads.start()                        # threads for upcoming calendar events, where chat files are written
    reminder_threads.start()                     # threads for due reminders
    server = LocalServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    if not allowed_hosts() and LOCAL:        # local only (shaft web on --local): the pages wait for a tailnet name
        log(f"web: local only — /app/v1 on 127.0.0.1:{PORT} for the Mac app; no tailnet name recorded, so the pages "
            "answer no one until shaft web on runs in a terminal")
    elif not allowed_hosts():                # every request would be refused: say so where it is read
        log("web: no tailnet name recorded and tailscale cannot be asked from here: run shaft web on in a terminal")
    log(f"web listening on 127.0.0.1:{PORT} (logins {sorted(allowed_logins())}, hosts {sorted(allowed_hosts())}, "
        f"local {'on' if LOCAL else 'off'})")
    tailnet = url() if allowed_hosts() or not LOCAL else "none (local only)"
    print(f"SHAFT web UI on http://127.0.0.1:{PORT} (tailnet: {tailnet}"
          + (f"; Mac app: http://127.0.0.1:{PORT}/app/v1" if LOCAL else "") + f") — {datetime.now():%H:%M}")
    from .claudelogin import login as claude_login
    stop_handlers = {}

    def stop(signum, _frame):
        for sig in stop_handlers:
            signal.signal(sig, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP):
                if signal.getsignal(sig) != signal.SIG_IGN:
                    stop_handlers[sig] = signal.signal(sig, stop)
        server.serve_forever()
    finally:
        claude_login.cancel(stopping=True)
        speech.stop_all()
        for sig, previous in stop_handlers.items():
            signal.signal(sig, previous)
    return 0


def _pair_local(name: str | None, as_json: bool) -> int:
    """`shaft web pair --local`: pair the Mac app on this Mac without a link — a device acting as api.LOCAL_LOGIN, its
    bearer printed once (one JSON line with --json, for the app's setup; else key: value lines). Never logged."""
    from .api import LOCAL_LOGIN

    def refuse(message: str) -> int:
        print(json.dumps({"ok": False, "error": message}) if as_json else message,
              file=sys.stdout if as_json else sys.stderr)
        return 1
    from .core import say
    if not LOCAL:
        return refuse(say("local pairing is off (SHAFT_WEB_LOCAL): run shaft web on --local first",
                          "The web service on this Mac is not set up for this app yet: run Install again."))
    try:                                       # an unreadable .env or unwritable devices.json is a refusal, never a
        logins = allowed_logins()              # traceback with nothing on stdout (the --json contract)
    except (OSError, ValueError) as e:
        return refuse(f"cannot read SHAFT_API_LOGINS from the .env file: {e}")
    if LOCAL_LOGIN not in logins:              # the app's chats reach the API as this login (web_chat): refused there
        return refuse(say(f"{LOCAL_LOGIN} is not in SHAFT_API_LOGINS: run shaft api on --local first",
                          "The API on this Mac is not set up for this app yet: run Install again."))
    name = name or f"mac {datetime.now():%Y-%m-%d %H:%M}"
    try:
        dev, secret = add_device(name, LOCAL_LOGIN, "macos")
    except (OSError, ValueError) as e:
        return refuse(f"cannot record the paired device in {_store('devices.json')}: {e}")
    got = {"base_url": f"http://127.0.0.1:{PORT}", "device": dev, "secret": secret, "name": name,
           "login": LOCAL_LOGIN}
    print(json.dumps({"ok": True, **got}) if as_json else "\n".join(f"{k}: {v}" for k, v in got.items()))
    return 0


def restart(force: bool = False) -> int:
    """`shaft web restart`: restart the installed com.shaft.web in its current mode — tailnet, local or both, as
    `web on` left it (SHAFT_WEB_LOCAL in the settings file, the tailnet name in hosts.json). It never runs `tailscale
    serve` nor changes a setting, so a local-only Mac's restart needs no Tailscale. Under the same barrier as `api
    restart` (api.service_on): while an instance is replying, nothing is restarted unless forced. Not installed:
    refused, naming the verb that installs it. What picks up a saved setting the running service holds another value
    of (settings.not_live)."""
    from . import autonomy
    from .api import say, service_on
    if not autonomy.installed("web"):
        print(say("the web service is not installed: run shaft web on (or shaft web on --local) first",
                  "The web service is not installed on this Mac, so there is nothing to restart."))
        return 1
    if service_on("web", force):
        return 1
    log("web restarted in its current mode (no tailscale serve; settings unchanged)")
    print("web service restarted")
    return 0


def command(action: str, name: str | None = None, everything: bool = False, local: bool = False,
            as_json: bool = False, force: bool = False) -> int:
    """`shaft web on` needs SHAFT_API_LOGINS, records this Mac's tailnet name, installs the service and exposes it with
    `tailscale serve`; `on --local` never runs Tailscale: it sets SHAFT_WEB_LOCAL=on (the settings file) and installs
    the service, reachable at 127.0.0.1 for /app/v1 only. `restart` restarts the installed service in its current mode
    (restart()). `pair` prints a one-time link for a browser or an app; `pair --local` pairs the Mac app on this Mac
    directly (_pair_local), `--json` for its setup."""
    from . import autonomy
    from .api import _tailscale, say, service_on
    if local and action not in ("on", "pair"):
        print(f"--local goes with on or pair, not {action}", file=sys.stderr)
        return 2
    if as_json and action not in ("pair", "on", "restart"):
        print(f"--json goes with pair, on or restart, not {action}", file=sys.stderr)
        return 2
    if force and action not in ("on", "restart"):
        print(f"--force goes with on or restart, not {action}", file=sys.stderr)
        return 2
    if as_json and action in ("on", "restart"):
        if local:
            print("--json goes with on for the tailnet install, not on --local", file=sys.stderr)
            return 2
        from .api import json_verb
        return json_verb(lambda: command(action, force=force))
    if action == "serve":
        return serve()
    if action == "restart":
        return restart(force)
    if action == "pair" and local:
        return _pair_local(name, as_json)
    if action == "pair":
        if not allowed_logins():
            message = "no SHAFT_API_LOGINS — run: shaft api on (it records your tailnet login)"
            if as_json:
                message = "This Mac has no tailnet login yet: set up Tailscale again from the start."
            print(json.dumps({"ok": False, "error": message}) if as_json else message)
            return 1
        if as_json and not allowed_hosts():     # a tailnet link needs the name `shaft web on` recorded
            print(json.dumps({"ok": False, "error": "the web service is not on the tailnet yet: set up Tailscale first"}))
            return 1
        link = new_pairing(name or f"browser {datetime.now():%Y-%m-%d %H:%M}")
        if as_json:
            print(json.dumps({"ok": True, "link": link, "expires_minutes": PAIR_MINUTES}))
        else:
            print(f"Open this link in the browser to pair (valid {PAIR_MINUTES} minutes, once):\n\n  {link}\n")
        return 0
    if action == "on" and local:
        from . import settings
        from .api import LOCAL_LOGIN
        try:
            logins = allowed_logins()
        except (OSError, ValueError) as e:
            print(f"cannot read SHAFT_API_LOGINS from the .env file: {e}", file=sys.stderr)
            return 1
        if LOCAL_LOGIN not in logins:              # the Mac app's chats reach the API as this login (web_chat)
            print(say(f"{LOCAL_LOGIN} is not in SHAFT_API_LOGINS — run: shaft api on --local first",
                      "The API on this Mac is not set up for this app yet: run Install again."))
            return 1
        try:
            settings.set_values({"SHAFT_WEB_LOCAL": "on"})
        except (settings.Refused, OSError, ValueError) as e:     # e.g. .supervisor/settings.env not writable
            print(f"cannot set SHAFT_WEB_LOCAL=on: {e}", file=sys.stderr)
            return 1
        if service_on("web", force):
            return 1
        log(f"web on, local: /app/v1 at http://127.0.0.1:{PORT} for the Mac app (no tailscale serve)")
        print(say(f"\nSHAFT web service on this Mac: http://127.0.0.1:{PORT} (/app/v1 for the Mac app; the pages stay "
                  f"tailnet-only)\n  pair the Mac app: shaft web pair --local --name <this mac>",
                  f"web service running on this Mac (127.0.0.1:{PORT}, for this app only)"))
        return 0
    if action == "unpair":
        if not name and not everything:
            print("unpair what? shaft web unpair <device id or name> | --all")
            return 1
        n = unpair(None if everything else name)
        print(f"{n} browser(s) unpaired")
        return 0 if n else 1
    if action == "on":
        if not allowed_logins():
            print(say("no SHAFT_API_LOGINS — run: shaft api on (it records your tailnet login)",
                      "This Mac has no tailnet login yet: set up Tailscale again from the start."))
            return 1
        from .api import tailnet_problem
        if problem := tailnet_problem():
            print(problem)
            return 1
        if not record_hosts():              # the service cannot ask tailscale itself (launchd): it reads this
            print(say("cannot read this Mac's tailnet name: is Tailscale running? (tailscale status)",
                      "Tailscale did not answer from this session: open the Tailscale app, make sure you are logged in "
                      "and connected, then Try again."))
            return 1
        _hosts["at"] = 0.0
        if service_on("web", force):
            return 1
        r = _tailscale("serve", "--bg", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{PORT}")
        if r.returncode != 0:
            print(say(f"tailscale serve failed: {(r.stderr or r.stdout).strip()}",
                      f"Tailscale could not put SHAFT on your tailnet: {(r.stderr or r.stdout).strip()}"))
            return 1
        log(f"web exposed on the tailnet at {url()} (tailscale serve, tailnet only)")
        print(f"\nSHAFT web UI (tailnet only): {url()}\n  pair a browser: shaft web pair --name <laptop|phone>")
        return 0
    if action == "off":
        _tailscale("serve", f"--https={HTTPS_PORT}", "off")
        autonomy.service("web", "off")
        print("SHAFT web UI removed from the tailnet and stopped")
        return 0
    autonomy.service("web", "status")
    print(f"url: {url()}  ·  allowed: {', '.join(sorted(allowed_logins())) or '(none)'}")
    if LOCAL:
        print(f"local: http://127.0.0.1:{PORT}/app/v1 for the Mac app (SHAFT_WEB_LOCAL on)")
    ds = devices()
    apps = {k for k, v in ds.items() if v.get("platform")}
    print(f"paired browsers: {len(ds) - len(apps)}")
    for k, v in sorted(ds.items(), key=lambda kv: kv[1].get("created", "")):
        if k not in apps:
            print(f"  {k}  {v.get('name')}  paired {v.get('created', '')[:16]}  last seen {v.get('last_seen', '')[:16]}")
    problem = apns.configured()
    print(f"native apps: {len(apps)}  ·  native push: {'ready' if not problem else f'off: {problem}'}")
    for k, v in sorted(ds.items(), key=lambda kv: kv[1].get("created", "")):
        if k in apps:
            push = apns.status(k)
            print(f"  {k}  {v.get('name')} ({v['platform']})  paired {v.get('created', '')[:16]}  last seen "
                  f"{v.get('last_seen', '')[:16]}  push {'on' if push.get('on') else 'off'}"
                  + (f" ({push['env']})" if push.get("env") else "") + (f": {push['reason']}" if push.get("reason") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(serve())

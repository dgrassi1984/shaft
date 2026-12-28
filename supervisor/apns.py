"""Native push: a title through APNs, the message fetched over the tailnet (/app/v1/push/latest).
Retries stop after unpair or token replacement. Provider-token rejection clears the JWT cache; dead device tokens,
including DeviceTokenNotForTopic, remove only the matching registration.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

from . import core, webpush
from .core import knob, log

KEY_ID, _ = knob("SHAFT_APNS_KEY_ID", "", str.strip, "APNs signing key id; empty disables native push",
                 group="Ports and paths", services=("web", "runs", "listen"))
TEAM_ID, _ = knob("SHAFT_APNS_TEAM_ID", "", str.strip, "Apple developer team id for native push",
                  group="Ports and paths", services=("web", "runs", "listen"))
TOPIC, _ = knob("SHAFT_APNS_TOPIC", "", str.strip, "Native app bundle id used as the APNs topic",
                group="Ports and paths", services=("web", "runs", "listen"))
CURL = "/usr/bin/curl"
_lock = threading.Lock()
_token_lock = threading.Lock()
_cached: tuple = ()
_widget_lock = threading.Lock()
_widget_running = False
_widget_pending = False
_widget_last: float | None = None


def _key_path() -> Path:
    return core.SUP_DIR / "web" / "apns" / f"AuthKey_{KEY_ID}.p8"


def _config() -> str:
    return f"key id={KEY_ID!r}, team={TEAM_ID!r}, topic={TOPIC!r}, key path={str(_key_path())!r}"


def configured() -> str | None:
    missing = [name for name, value in (("SHAFT_APNS_KEY_ID", KEY_ID), ("SHAFT_APNS_TEAM_ID", TEAM_ID),
                                       ("SHAFT_APNS_TOPIC", TOPIC)) if not value]
    if not _key_path().is_file() or not os.access(_key_path(), os.R_OK):
        missing.append("readable APNs key file")
    return f"native push off: missing {', '.join(missing)} ({_config()})" if missing else None


def _path() -> Path:
    return core.SUP_DIR / "web" / "apns.json"


def _widget_path() -> Path:
    return _path().with_name("apns-widgets.json")


def devices() -> dict:
    return _read(_path())


def widget_devices() -> dict:
    return _read(_widget_path())


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _changing():
    """The thread lock and a file lock: the web service registers tokens while any process that pushes drops dead ones,
    and a save from a stale read would lose the other's change."""
    with _lock:
        path = _path().with_name(".apns.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield


def _save(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def register(device: str, token: str, env: str, topic: str, platform: str, time_sensitive: str = "unknown") -> None:
    if time_sensitive not in ("enabled", "disabled", "unsupported", "unknown"):
        raise ValueError("invalid time_sensitive setting")
    _register(_path(), device, token, env, topic, platform=platform, time_sensitive=time_sensitive)


def register_widgets(device: str, token: str, env: str, topic: str) -> None:
    _register(_widget_path(), device, token, env, topic)


def _register(path: Path, device: str, token: str, env: str, topic: str, **extra) -> None:
    if not isinstance(token, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2})+", token):
        raise ValueError("APNs token must be nonempty hex bytes")
    if env not in {"sandbox", "production"}:
        raise ValueError("APNs env must be sandbox or production")
    if topic != TOPIC:
        raise ValueError(f"APNs topic must equal SHAFT_APNS_TOPIC={TOPIC!r}")
    if "platform" in extra and extra["platform"] not in {"ios", "macos"}:
        raise ValueError("APNs platform must be ios or macos")
    with _changing():
        data = _read(path)
        data[device] = {"token": token.lower(), "env": env, "topic": topic, **extra,
                        "registered": time.strftime("%Y-%m-%dT%H:%M:%S")}
        _save(data, path)


def unregister(device: str) -> bool:
    return _unregister(_path(), device)


def unregister_widgets(device: str) -> bool:
    return _unregister(_widget_path(), device)


def _unregister(path: Path, device: str, sub: dict | None = None) -> bool:
    with _changing():
        data = _read(path)
        if sub is not None and data.get(device) != sub:
            return False
        gone = data.pop(device, None) is not None
        if gone:
            _save(data, path)
    return gone


def status(device: str) -> dict:
    sub = devices().get(device) or {}
    reason = configured() or ("APNs topic changed: " + _config() if sub and sub["topic"] != TOPIC else "")
    reason = reason or ("" if sub else "device has no APNs token")
    return {"on": bool(sub) and not reason, "env": sub.get("env"), "reason": reason,
            "time_sensitive": sub.get("time_sensitive", "unknown")}


def provider_token(now: float | None = None) -> str:
    global _cached
    now = time.time() if now is None else now
    reason = configured()
    if reason:
        raise webpush.PushError(reason)
    st = _key_path().stat()
    identity = (KEY_ID, TEAM_ID, TOPIC, str(_key_path()), st.st_mtime_ns, st.st_size)
    with _token_lock:
        if _cached and _cached[0] == identity and 0 <= now - _cached[1] < 50 * 60:
            return _cached[2]
        head = {"alg": "ES256", "kid": KEY_ID}
        claims = {"iss": TEAM_ID, "iat": int(now)}
        signing = ".".join(webpush.b64url(json.dumps(v, separators=(",", ":")).encode()) for v in (head, claims))
        r = subprocess.run([webpush.OPENSSL, "dgst", "-sha256", "-sign", str(_key_path())],
                           input=signing.encode(), capture_output=True, timeout=15)
        if r.returncode != 0:
            raise webpush.PushError(f"openssl could not sign APNs token: {r.stderr.decode(errors='replace').strip()}")
        token = signing + "." + webpush.b64url(webpush._der_to_raw(r.stdout))
        _cached = (identity, now, token)
        return token


def _send_one(device: str, sub: dict, event: dict) -> str:
    return _send(device, sub, event, _path())


def _send_widget(device: str, sub: dict) -> str:
    return _send(device, sub, None, _widget_path())


@contextlib.contextmanager
def _curl_config(header: str, url: str):
    """A descriptor curl reads these two from. Both carry a credential, and any process of the same user can read
    another's arguments."""
    lines = []
    for option, value in (("header", header), ("url", url)):
        if any(char in value for char in "\r\n\0"):
            raise webpush.PushError("invalid APNs curl config value")
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{option} = "{escaped}"\n')
    try:
        config = "".join(lines).encode()
    except UnicodeEncodeError:
        raise webpush.PushError("invalid APNs curl config value") from None
    read_fd, write_fd = os.pipe()
    try:
        try:
            os.set_blocking(write_fd, False)
            if os.write(write_fd, config) != len(config):
                raise webpush.PushError("APNs curl config does not fit in the pipe")
        except BlockingIOError:
            raise webpush.PushError("APNs curl config does not fit in the pipe") from None
        finally:
            os.close(write_fd)
        yield read_fd
    finally:
        os.close(read_fd)


def _send(device: str, sub: dict, event: dict | None, path: Path) -> str:
    global _cached
    try:
        reason = configured()
        if reason:
            raise webpush.PushError(reason)
        if sub["topic"] != TOPIC:
            raise webpush.PushError(f"registered topic={sub['topic']!r} differs from SHAFT_APNS_TOPIC")
        if event is None:
            payload = b'{"aps":{"content-changed":true}}'
            topic, push_type = f"{TOPIC}.push-type.widgets", "widgets"
        else:
            from .web_seen import badge              # the API owns seen state; read the badge at each attempt
            payload = json.dumps(webpush.apns_payload(event, badge(device))).encode()
            topic, push_type = TOPIC, "alert"
        host = "api.sandbox.push.apple.com" if sub["env"] == "sandbox" else "api.push.apple.com"
        token = provider_token()
        expiration = [] if event is None else ["--header", f"apns-expiration: {int(time.time()) + webpush.TTL_S}"]
        url = f"https://{host}/3/device/{sub['token']}"
        with _curl_config(f"authorization: bearer {token}", url) as fd:
            r = subprocess.run([CURL, "-q", "--config", f"/dev/fd/{fd}",
                                "--http2", "--silent", "--show-error", "--max-time", "15", "--request", "POST",
                                "--header", f"apns-topic: {topic}", "--header", f"apns-push-type: {push_type}",
                                "--header", "apns-priority: 10", *expiration,
                                "--header", "content-type: application/json", "--data-binary", "@-",
                                "--write-out", "\n%{http_code}"],
                               input=payload, capture_output=True, timeout=20, pass_fds=(fd,))
        if r.returncode != 0:
            why = r.stderr.decode(errors="replace").strip()
            for secret in (token, sub["token"]):            # curl may quote its config when it cannot read it
                why = why.replace(secret, "[redacted]")
            raise webpush.PushError(f"curl (exit {r.returncode}): {why}")
        body, _, code = r.stdout.decode(errors="replace").rpartition("\n")
        try:
            reason = json.loads(body).get("reason", "") if body else ""
        except ValueError:
            reason = body[:200]
        said = f"{code}: {reason}"
        if reason in {"ExpiredProviderToken", "InvalidProviderToken"}:
            with _token_lock:
                _cached = ()                         # keep the device, mint a new provider JWT on the next attempt
        if code == "410" or reason in {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}:
            if _unregister(path, device, sub):
                return said + ", removed"
            return said + ", an old token: stopped"
        if code.startswith("2"):
            return said
    except (OSError, subprocess.SubprocessError, webpush.PushError) as e:
        said = f"not sent: {e}"
    log(f"web: APNs to device {device}: {said} ({_config()})")
    return said


def _wake(subs: dict, event: dict) -> None:
    def run(device: str, sub: dict):
        for wait in (0, *webpush.RETRY_S):
            time.sleep(wait)
            from . import web
            if devices().get(device) != sub or device not in web.devices():
                return
            said = _send_one(device, sub, event)
            log(f"web: APNs to device {device} ({event['title']}): {said}")
            if said.startswith("2") or "removed" in said or "stopped" in said:
                return
    for device, sub in subs.items():
        threading.Thread(target=run, args=(device, sub), daemon=True, name="apns").start()


def refresh_widgets() -> None:
    """Coalesce widget refreshes in a daemon, including changes during the cooldown or send."""
    global _widget_running, _widget_pending
    try:
        if not widget_devices() or configured():
            return
        with _widget_lock:
            _widget_pending = True
            if not _widget_running:
                _widget_running = True
                try:
                    threading.Thread(target=_refresh_widgets, daemon=True, name="apns-widgets").start()
                except Exception:
                    _widget_running = False
                    raise
    except Exception:
        pass  # a widget refresh must never fail an operator action or an alert


def _refresh_widgets() -> None:
    global _widget_running, _widget_pending, _widget_last
    while True:
        now = time.monotonic()
        wait = _widget_last + 60 - now if _widget_last is not None else 0
        time.sleep(wait if wait > 0 else 3)
        with _widget_lock:
            _widget_pending = False
        try:
            if not configured():
                paired = webpush._paired()
                for device, sub in widget_devices().items():
                    if paired is not None and device not in paired:
                        _unregister(_widget_path(), device, sub)
                    elif widget_devices().get(device) == sub:
                        _send_widget(device, sub)
        except Exception as e:
            try:
                log(f"web: widget refresh: {type(e).__name__}: {e}")
            except OSError:
                pass
        with _widget_lock:
            _widget_last = time.monotonic()
            if not _widget_pending:
                _widget_running = False
                return

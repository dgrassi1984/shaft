"""The operator's Google accounts, shared by every Google service an instance may be granted.

One login (`shaft google login`) covers Gmail, Drive and Chat reads, Gmail drafts and Calendar reads/writes. Editing a
Google Doc needs no wider scope: the operator picks each document in Google's file picker (`pick_documents`).
The supervisor keeps each account's refresh token in .supervisor/google/<alias>.json (0600, outside every sandbox) with the OAuth client that
issued it and the scopes Google actually granted; instances never hold a credential. mail.py and calendar.py enforce
their own grants on top of an `Account`; nothing here knows about labels or calendars.

An instance's own Google account (its Gmail, and its Drive, Sheets, Docs and
Slides) is not the operator's: each login is a `google` key in the instance's key store (`instance_key_login`, one
bundle from KEY_SCOPES), refreshed by the broker (`refresh`) and added to its http_request calls like any key. It
may never be one of the operator's accounts (`operator_addresses`).

`urlopen` is the one door to Google; the tests put a fake Google behind it.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from . import core
from .httpserver import LocalServer, SerialLocalServer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR = "https://www.googleapis.com/auth/calendar.readonly"
# Labels on a draft an instance left (mail.label_message): Gmail changes a message's labels only through
# messages.modify, which gmail.compose cannot call. modify can also trash and relabel any message: SHAFT's code only
# ever changes labels on a covered draft it writes or updates (tests/test_mail_draft.py fails on any other write URL).
GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
# Drafts in the operator's mailbox (mail.py). Gmail has no drafts-only scope: compose can also send. SHAFT sends only a
# draft whose card the operator pressed Send on (mail_card.send, through Account.send_gmail_draft); nothing an instance
# can call does (tests/test_mail_draft.py fails on any send URL reached from the broker).
GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
DRIVE = "https://www.googleapis.com/auth/drive"
DRIVE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_FILE = "https://www.googleapis.com/auth/drive.file"
DRIVE_CREATE = "https://www.googleapis.com/upload/drive/v3/files"
SHEETS = "https://www.googleapis.com/auth/spreadsheets"
DOCS = "https://www.googleapis.com/auth/documents"
SLIDES = "https://www.googleapis.com/auth/presentations"
CALENDAR_EVENTS = "https://www.googleapis.com/auth/calendar.events"
CHAT_SPACES = "https://www.googleapis.com/auth/chat.spaces.readonly"
CHAT_MESSAGES = "https://www.googleapis.com/auth/chat.messages.readonly"
CHAT_MEMBERS = "https://www.googleapis.com/auth/chat.memberships.readonly"
# A message sent as the operator in a Chat conversation (gchat.send): only on a draft the operator asked to send —
# its card's Send, or their words in a later turn of a conversation (broker gchat_send). The account allows no other
# Chat write: no edit, delete or reaction (check_drive_write).
CHAT_SEND = "https://www.googleapis.com/auth/chat.messages.create"
# Operator consent; per-calendar write grants stay separate.
SCOPES = (GMAIL, GMAIL_COMPOSE, GMAIL_MODIFY, CALENDAR, CALENDAR_EVENTS, DRIVE_READONLY, DRIVE_FILE, CHAT_SPACES, CHAT_MESSAGES, CHAT_MEMBERS,
          CHAT_SEND)
SCOPE_NAMES = {GMAIL: "gmail.readonly", GMAIL_COMPOSE: "gmail.compose", CALENDAR: "calendar.readonly", CALENDAR_EVENTS: "calendar.events",
               GMAIL_MODIFY: "gmail.modify", DRIVE_READONLY: "drive.readonly", DRIVE_FILE: "drive.file", DRIVE: "drive",
               SHEETS: "spreadsheets", DOCS: "documents", SLIDES: "presentations",
               CHAT_SPACES: "chat.spaces.readonly", CHAT_MESSAGES: "chat.messages.readonly",
               CHAT_MEMBERS: "chat.memberships.readonly", CHAT_SEND: "chat.messages.create"}
# The only writes any operator account's session makes to Gmail, whatever its token allows: a draft upload (new or
# replaced) and a label change on one message. Account refuses every other one before a request exists, so no send,
# insert, import, trash, delete, batch or settings call can leave this process by a later mistake or a new caller.
# The one exception has its own method, Account.send_gmail_draft: sending one existing draft by its ID.
# An ID is plain (no escape that could hide a path), and never the word Gmail's own send URL puts in its place.
_GMAIL_WRITES = re.compile(r"(?:POST|PUT) /upload/gmail/v1/users/me/drafts(?:/(?!send$)[A-Za-z0-9_-]+)?"
                           r"|POST /gmail/v1/users/me/messages/(?!send/)[A-Za-z0-9_-]+/modify")
GOOGLE_DOCS = "https://docs.googleapis.com/v1/documents"
GMAIL_DRAFT_SEND = "https://gmail.googleapis.com/upload/gmail/v1/users/me/drafts/send"


class ForbiddenWrite(PermissionError):
    """An operator-account write that SHAFT refuses before opening a connection."""


def check_gmail_write(method: str, url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).lower()
    if method == "GET" or not ((parts.hostname or "").lower().startswith("gmail.") or "/gmail/" in path):
        return
    if (parts.hostname or "").lower() != "gmail.googleapis.com" or not _GMAIL_WRITES.fullmatch(f"{method} {parts.path}"):
        raise ForbiddenWrite(f"refused: {method} {parts.path} is not a Gmail write SHAFT makes on an operator's "
                             "account (only draft uploads and label changes; never a send)")


def check_drive_write(method: str, url: str) -> None:
    """The operator's Drive token may create one file through the upload endpoint."""
    if method == "GET" or method == "POST" and url == DRIVE_CREATE:
        return
    parts = urllib.parse.urlsplit(url)
    # Pin the other operator-account API writes to their existing routes. A Google batch endpoint
    # could contain a Drive write even when the outer URL does not name Drive.
    if parts.scheme == "https" and not any((parts.query, parts.fragment)):
        if parts.netloc == "gmail.googleapis.com":
            check_gmail_write(method, url)
            return
        if (parts.netloc, method, parts.path) == ("chat.googleapis.com", "POST", "/v1/spaces/-/messages:search"):
            return
        if (parts.netloc == "chat.googleapis.com" and method == "POST"
                and re.fullmatch(r"/v1/spaces/[A-Za-z0-9_-]+/messages", parts.path)):   # gchat.send: one new message
            return
        if (parts.netloc == "www.googleapis.com" and method in ("POST", "PATCH")
                and re.fullmatch(r"/calendar/v3/calendars/[^/]+/events(?:/[^/]+)?", parts.path)):
            return
    raise ForbiddenWrite(f"refused: {method} {parts.path} is not an allowed operator-account write")


# What still works without a scope that was added to the consent later, said before its missing-scope message.
LATER_SCOPES = {GMAIL_COMPOSE: "Drafting needs Log in again. ", GMAIL_MODIFY: "Labelling drafts needs Log in again. ",
                DRIVE_FILE: "Exporting to Google Slides and changing Google Docs need Log in again. ",
                CHAT_SEND: "Sending Google Chat drafts needs Log in again. "}
# What an instance's own Google key may be granted (a bundle of scopes, all or nothing), and the hosts its token is
# good for (the key is bound to them).
# gmail.modify: read, send, label, trash; never a permanent delete, the settings or anything outside Gmail.
# drive: every file in its Drive and every file shared with it, Sheets, Docs and Slides; it can
# share, trash and permanently delete its own files. www.googleapis.com serves Drive v3 and its uploads (and other
# Google APIs, which refuse a token without their scope).
KEY_SCOPES = {"gmail.modify": ((GMAIL_MODIFY,), ("gmail.googleapis.com",)),
              "drive": ((DRIVE, SHEETS, DOCS, SLIDES),
                        ("www.googleapis.com", "sheets.googleapis.com", "docs.googleapis.com", "slides.googleapis.com"))}
GMAIL_PROFILE = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
DRIVE_ABOUT = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)"
CALENDAR_PRIMARY = "https://www.googleapis.com/calendar/v3/calendars/primary"
ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
CLIENT_RE = ALIAS_RE                                 # an OAuth client's name (GMAIL_<NAME>_CLIENT_ID)
# Google's quotas are per user per minute, shared by every instance granted the account: Gmail's hit in M0 of
# An answer over quota is waited out, Retry-After first, for this long at most.
QUOTA_WAIT_S = 60
urlopen = urllib.request.urlopen
sleep = time.sleep
_PRESSED = object()       # what Account._response takes as the operator's press; never leaves this module


class AccountError(RuntimeError):
    """Something only the operator can fix (the OAuth client, a login, a scope, a grant); the message names it, and
    `fix` (when it is a login or a scope) carries the steps as data, for the apps and the web UI to offer as buttons."""

    def __init__(self, message: str, fix: dict | None = None):
        super().__init__(message)
        self.fix = fix


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"Google answered HTTP {status}: {detail}")
        self.status = status


# -- accounts: one refresh token per alias, in the supervisor's folder ---------------------------------------------
def accounts_dir() -> Path:
    return core.SUP_DIR / "google"    # read at call time: tests move SUP_DIR


def old_accounts_dir() -> Path:
    """Where mail-only logins kept the account files before one login served every Google service (`shaft google migrate` moves them)."""
    return core.SUP_DIR / "mail"


def unmigrated() -> list[str]:
    """Account files still in the old folder: until moved, they are not read (one location, never two)."""
    d = old_accounts_dir()
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def account(alias: str) -> dict | None:
    if not ALIAS_RE.match(alias or ""):
        return None
    try:
        data = json.loads((accounts_dir() / f"{alias}.json").read_text())
        return data if isinstance(data, dict) and data.get("refresh_token") else None
    except (OSError, ValueError):
        return None


def accounts() -> dict[str, dict]:
    d = accounts_dir()
    return {p.stem: a for p in sorted(d.glob("*.json")) if (a := account(p.stem))} if d.is_dir() else {}


def scopes(data: dict) -> set[str]:
    """The scopes Google granted an account's token, as its login recorded them (space-separated, as Google says)."""
    return set(str(data.get("scope") or "").split())


def scope_text(data: dict) -> str:
    got = scopes(data)
    return ", ".join(SCOPE_NAMES[s] for s in SCOPES if s in got) or "none"


def login_command(alias: str, data: dict | None = None) -> str:
    data = data or account(alias) or {}
    client = (data.get("client") or "").removesuffix(":web")
    return (f"shaft google login {alias} {data.get('address') or '<address>'}"
            + (f" --client {client}" if client and client != alias else ""))


CONSOLE_SCOPES = "https://console.cloud.google.com/auth/scopes"


def console_url(client: str, secrets_env: dict[str, str] | None = None) -> str:
    """Google Cloud's Data Access page for the project of `client`'s OAuth client: a client ID starts with its project's
    number, which the console takes as `project`. Without the ID (not in .env), the page for whichever project the
    console last showed."""
    env = core.secrets_env() if secrets_env is None else secrets_env
    name = client.removesuffix(":web")
    for key in (client_keys(name)[0], client_keys(name + ":web")[0]):     # the Desktop client, else the Web one
        if m := _CLIENT_ID.fullmatch(env.get(key) or ""):
            return f"{CONSOLE_SCOPES}?project={m[1]}"
    return CONSOLE_SCOPES


_CLIENT_ID = re.compile(r"([0-9]+)-[A-Za-z0-9_]+\.apps\.googleusercontent\.com")


def fix(alias: str, data: dict | None, scope: str | None = None, *,
        secrets_env: dict[str, str] | None = None) -> dict:
    """The operator's way out of a missing scope (`scope` given: add it in Google Cloud, then log in again) or a lost
    login (log in again), as data: `kind` google_scope | google_login, the account (`alias`, `address`, `client`), the
    scope's short name, the Data Access page and the CLI command. No credential: a client ID's project number at most.
    `web` says whether this server has the Web application client a browser's "Log in again" (/google/login) needs."""
    data = data or {}
    client = (data.get("client") or alias).removesuffix(":web")
    env = core.secrets_env() if secrets_env is None else secrets_env
    out = {"kind": "google_scope" if scope else "google_login", "alias": alias, "address": data.get("address") or "",
           "client": client, "command": login_command(alias, data),
           "web": all(env.get(k) for k in client_keys(client + ":web"))}
    if scope:
        out["scope"] = SCOPE_NAMES.get(scope, scope)
        out["console"] = console_url(client, env)
    return out


def missing_scope_message(alias: str, data: dict, scope: str) -> str:
    """Consent cannot grant a scope the project's Data Access list omits. Name both operator steps, for the CLI
    refusal and the Access page alike, using the account's project/client rather than a guessed default."""
    client = (data.get("client") or alias).removesuffix(":web")
    return (f"Google account {alias!r} lacks {SCOPE_NAMES.get(scope, scope)}. Add {scope} in Google Cloud → "
            f"Google Auth Platform → Data Access for client {client}'s project "
            "(https://console.cloud.google.com/auth/scopes), then Log in again on Access or run "
            f"`{login_command(alias, data)}` again and tick it.")


def _save_account(alias: str, data: dict) -> Path:
    d = accounts_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    path = d / f"{alias}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(data, indent=1))
    os.chmod(path, 0o600)
    return path


def save_new_account(alias: str, data: dict) -> Path:
    """Publish a complete account file only if no other writer has claimed its alias."""
    d = accounts_dir()
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    path = d / f"{alias}.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=d) as draft:
        json.dump(data, draft, indent=1)
        draft.flush()
        os.link(draft.name, path)
    return path


def migrate() -> list[str]:
    """Move the account files from .supervisor/mail/ to .supervisor/google/ (0600 kept, the folder 0700), and remove
    the old folder once empty. An alias present in both with different contents is refused, both left as they are.
    Idempotent: a second run finds nothing to move. Returns the lines to print."""
    old, new = old_accounts_dir(), accounts_dir()
    if not old.is_dir():
        return [f"nothing to migrate: {old} does not exist"]
    out, clashes = [], []
    for src in sorted(old.glob("*.json")):
        dst = new / src.name
        if dst.exists():
            if dst.read_bytes() != src.read_bytes():
                clashes.append(src.stem)
                continue
            src.unlink()
            out.append(f"{src.stem}: already in {new}, the old copy removed")
            continue
        new.mkdir(parents=True, exist_ok=True)
        os.chmod(new, 0o700)
        os.replace(src, dst)
        os.chmod(dst, 0o600)
        out.append(f"{src.stem}: moved to {dst}")
    if clashes:
        raise AccountError(f"{', '.join(clashes)} exist in both {old} and {new} with different contents: nothing done "
                           f"for them; keep the right one (normally the newer login in {new}) and delete the other")
    try:
        old.rmdir()
        out.append(f"removed the empty {old}")
    except OSError:
        out.append(f"{old} is not empty (left as it is): {', '.join(p.name for p in old.iterdir())}")
    return out


def client_keys(client: str) -> tuple[str, str]:
    """The .env names of an OAuth client's ID and secret: GMAIL_<CLIENT>_CLIENT_ID / _CLIENT_SECRET (named for
    mail first, kept for every Google service: the .env is the operator's). Internal client names ending
    in :web select the separately configured Web application credentials, including when refreshing a saved login."""
    web = client.endswith(":web")
    client = client.removesuffix(":web")
    stem = f"GMAIL_{client.upper().replace('-', '_')}" + ("_WEB" if web else "")
    return f"{stem}_CLIENT_ID", f"{stem}_CLIENT_SECRET"


def clients(secrets_env: dict[str, str]) -> list[str]:
    """Names of the saved Desktop clients, with both credentials present."""
    names = []
    for key, value in secrets_env.items():
        if not value or not (match := re.fullmatch(r"GMAIL_([A-Z0-9_]+)_CLIENT_ID", key)):
            continue
        name = match[1].lower().replace("_", "-")
        if CLIENT_RE.fullmatch(name) and not name.endswith("-web") and secrets_env.get(client_keys(name)[1]):
            names.append(name)
    return sorted(names)


@contextmanager
def client_write_lock():
    """Keep the CLI and the app from writing a client at the same time."""
    core.SUP_DIR.mkdir(exist_ok=True)
    with (core.SUP_DIR / "google-clients.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


CLIENT_JSON_MAX = 64 * 1024     # Google's client JSON is under 1 KB; anything this large is not one


def client_from_json(text: str) -> tuple[str, str]:
    """The ID and secret of a Desktop app OAuth client, from the JSON Google Cloud downloads for it
    (`{"installed": {"client_id", "client_secret", …}}`). A Web application client (`{"web": …}`) is refused with
    the fix: its redirect URIs are fixed in advance, so the loopback login on a free port cannot use it."""
    if len(text) > CLIENT_JSON_MAX:
        raise AccountError(f"that file is {len(text)} bytes: not the client JSON Google Cloud downloads (under 1 KB)")
    try:
        data = json.loads(text)
    except ValueError:
        raise AccountError("that file is not JSON: download the client's JSON from Google Cloud → Google Auth "
                           "Platform → Clients (the download button beside the Desktop app client)") from None
    if not isinstance(data, dict):
        raise AccountError("that JSON is not an OAuth client: download the Desktop app client's JSON from Google Cloud")
    if "installed" not in data:
        if "web" in data:
            raise AccountError("This is a Web application client: create a Desktop app client instead (Google Cloud "
                               "→ Google Auth Platform → Clients → Create client → Application type: Desktop app)")
        raise AccountError(f"that JSON is not a Desktop app OAuth client (it has {', '.join(map(str, data)) or 'nothing'}, "
                           "not \"installed\"): create a Desktop app client and download its JSON")
    inner = data["installed"]
    out = []
    for key in ("client_id", "client_secret"):
        value = inner.get(key) if isinstance(inner, dict) else None
        if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value.strip()):
            raise AccountError(f"the Desktop app client JSON has no usable installed.{key}: download it again from "
                               "Google Cloud → Google Auth Platform → Clients")
        out.append(value.strip())
    return out[0], out[1]


def save_client(client: str, text: str) -> list[str]:
    """Keep a Desktop app client from Google's JSON as GMAIL_<CLIENT>_CLIENT_ID / _CLIENT_SECRET in the project .env
    (core.set_secret_env_many). Returns the aliases of saved accounts that logged in with this client under
    another ID: a refresh token works only with the client that issued it, so each needs its login again."""
    if not CLIENT_RE.fullmatch(client or ""):
        raise AccountError(f"{client!r} is not an OAuth client name (lowercase letters, digits, -, starting with a letter)")
    if client.endswith("-web"):
        # GMAIL_<X>_WEB_CLIENT_ID is <x>'s Web application client (client_keys): never overwritten from here
        raise AccountError(f"{client!r} ends in -web, the names of {client.removesuffix('-web')!r}'s Web application "
                           "client: choose another name")
    cid, secret = client_from_json(text)
    id_key, secret_key = client_keys(client)
    before = core.secrets_env().get(id_key)
    core.set_secret_env_many({id_key: cid, secret_key: secret})
    if not before or before == cid:
        return []
    return sorted(alias for alias, data in accounts().items()
                  if (data.get("client") or alias).removesuffix(":web") == client)


def _client(client: str, secrets_env: dict[str, str]) -> tuple[str, str]:
    """An account's OAuth client, by name. One per Google organisation at least: an Internal app (work.example) only
    signs in its own organisation's users, so a personal Google account needs its own client (an External app in
    production). A refresh token works only with the client that issued it, so each account records its own."""
    if not CLIENT_RE.fullmatch((client or "").removesuffix(":web")):
        raise AccountError(f"{client!r} is not an OAuth client name (lowercase letters, digits, -)")
    keys = client_keys(client)
    missing = [k for k in keys if not secrets_env.get(k)]
    if missing:
        raise AccountError(f"Google client {client!r} needs {' and '.join(missing)} in {core.PROJECT / '.env'} (the "
                           f"{'Web application' if client.endswith(':web') else 'Desktop'} OAuth client of its Google Cloud app: "
                           "README, Google accounts)")
    return secrets_env[keys[0]], secrets_env[keys[1]]


def _error_text(e: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(e.read() or b"{}")
    except ValueError:
        return e.reason or str(e.code)
    err = body.get("error")
    if isinstance(err, dict):
        return err.get("message") or json.dumps(err)[:300]
    return " ".join(str(x) for x in (err, body.get("error_description")) if x) or str(e.code)


def _over_quota(status: int, detail: str) -> bool:
    return status == 429 or (status == 403 and any(k in detail.casefold() for k in
            ("quota exceeded", "rate limit exceeded", "ratelimitexceeded")))


def _retry_after(e: urllib.error.HTTPError) -> float:
    try:
        return max(0.0, float((e.headers or {}).get("Retry-After") or 0))
    except ValueError:
        return 0.0


def refresh(client: str, refresh_token: str, secrets_env: dict[str, str], who: str, again: str) -> tuple[str, float]:
    """A fresh access token from a refresh token, with the OAuth client that issued it: (token, expiry as a Unix
    time). `who` names the login in an error and `again` is the command that redoes it; a refused refresh never
    comes back as an empty answer. The one refresh path, for operator accounts and instance keys alike."""
    cid, secret = _client(client, secrets_env)
    try:
        data = _post_form(TOKEN_URL, {"client_id": cid, "client_secret": secret, "grant_type": "refresh_token",
                                      "refresh_token": refresh_token})
    except urllib.error.HTTPError as e:
        raise AccountError(f"{who}: Google refused its login ({_error_text(e)}); the operator runs `{again}` "
                           "again") from None
    return data["access_token"], time.time() + int(data.get("expires_in") or 3600)


def operator_addresses() -> set[str]:
    """The addresses of the operator's own Google accounts (casefolded): never an instance's own key, which has no
    label check, so the operator's mailbox would be read whole."""
    return {str(a.get("address") or "").casefold() for a in accounts().values()} - {""}


def _post_form(url: str, form: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urlopen(req, timeout=30) as resp:
        return json.load(resp)


class Account:
    """One account's API session, for one broker run or one command, shared by its services: its access token is
    kept and refreshed when it expires (or when Google says it no longer holds)."""

    def __init__(self, alias: str, secrets_env: dict[str, str]):
        if not ALIAS_RE.match(alias or ""):
            raise AccountError(f"{alias!r} is not a Google account alias (lowercase letters, digits, -)")
        self.alias, self.secrets = alias, secrets_env
        self._token, self._expires = "", 0.0
        self._lock = threading.Lock()

    def _saved(self) -> dict:
        saved = account(self.alias)
        if not saved and self.alias in unmigrated():
            raise AccountError(f"Google account {self.alias!r} is not read: its file is still in {old_accounts_dir()} "
                               "(the old mail folder); the operator runs `shaft google migrate`")
        if not saved:
            raise AccountError(f"Google account {self.alias!r} is not logged in: the operator runs "
                               f"`shaft google login {self.alias} <address>`",
                               fix(self.alias, None, secrets_env=self.secrets))
        return saved

    @property
    def address(self) -> str:
        return self._saved().get("address", "?")

    def require(self, scope: str) -> "Account":
        """This account, if its token was granted `scope`; otherwise the login command that grants it. Checked
        before any call to Google, so a missing scope never comes back as an empty result."""
        saved = self._saved()
        if scope not in scopes(saved):
            raise AccountError(f"Google account {self.alias!r} ({saved.get('address', '?')}) was not granted "
                               f"{SCOPE_NAMES.get(scope, scope)} (its login granted: {scope_text(saved)}); the operator "
                               f"runs `{login_command(self.alias, saved)}` again and ticks it",
                               fix(self.alias, saved, scope, secrets_env=self.secrets))
        return self

    def token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires - 60:
                return self._token
            saved = self._saved()
            if not saved.get("client"):
                raise AccountError(f"Google account {self.alias!r} ({saved.get('address', '?')}) names no OAuth client; "
                                   f"the operator runs `shaft google login {self.alias} "
                                   f"{saved.get('address', '<address>')} --client <name>` again")
            try:
                self._token, self._expires = refresh(
                    saved["client"], saved["refresh_token"], self.secrets,
                    f"Google account {self.alias!r} ({saved.get('address', '?')})",
                    login_command(self.alias, saved))
            except AccountError as e:      # Google refused the login (revoked, expired): log in again
                raise AccountError(str(e), e.fix or fix(self.alias, saved, secrets_env=self.secrets)) from None
            return self._token

    def get(self, url: str, **params) -> dict:
        """GET one Google API URL as this account."""
        return self._request("GET", url, None, **params)

    def post(self, url: str, body: dict, **params) -> dict:
        return self._request("POST", url, body, **params)

    def upload(self, method: str, url: str, body: bytes, content_type: str, **params) -> dict:
        """POST or PUT raw upload bytes through the normal authentication and retry path."""
        if method not in ("POST", "PUT"):
            raise ValueError("uploads require POST or PUT")
        return self._response(method, url, body, json.load, 30,
                              headers={"Content-Type": content_type}, **params)

    def send_gmail_draft(self, draft_id: str, body: bytes, content_type: str) -> dict:
        """Send one existing draft with the message given (mail.send_draft): the operator's Send on its card, and the only
        send this account makes. Without a draft's ID Google would send a new message, so the body must name it."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(draft_id or "")) \
                or f'"id": "{draft_id}"'.encode() not in body.split(b"message/rfc822", 1)[0]:
            raise ForbiddenWrite("refused: only an existing draft can be sent")
        return self._response("POST", GMAIL_DRAFT_SEND, body, json.load, 60, headers={"Content-Type": content_type},
                              pressed=_PRESSED, uploadType="multipart")

    def edit_google_doc(self, file: str, revision: str, requests: list[dict]) -> dict:
        """Insert and delete text in one Google Doc (gdoc_edit.apply): the operator's Apply on the card that shows the
        change, and the only change this account makes to a file. Google refuses it unless the document is still at
        `revision`, so sending it again after a lost connection can never apply it twice."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,}", str(file or "")) or not revision or not requests \
                or any(len(r) != 1 or not set(r) <= {"insertText", "deleteContentRange"} for r in requests):
            raise ForbiddenWrite("refused: only text changes to one revision of a Google Doc")
        return self._response("POST", f"{GOOGLE_DOCS}/{file}:batchUpdate",
                              {"requests": requests, "writeControl": {"requiredRevisionId": revision}}, json.load, 60,
                              pressed=_PRESSED)

    def patch(self, url: str, body: dict, *, etag: str = "", **params) -> dict:
        return self._request("PATCH", url, body, headers={"If-Match": etag} if etag else {}, **params)

    def _request(self, method: str, url: str, body: dict | None, *, headers: dict | None = None, **params) -> dict:
        """One door and the same refresh/quota handling for reads and writes.
        Transport failures are not retried: an insert may already have reached Google."""
        return self._response(method, url, body, json.load, 30, headers=headers, **params)

    def download(self, url: str, max_bytes: int, timeout: int = 120, **params) -> bytes:
        """GET bytes, reading at most one byte beyond the cap to detect an oversized response."""
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")

        def read(resp):
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"download is at least {len(data)} bytes, more than {max_bytes} bytes allowed")
            return data

        return self._response("GET", url, None, read, timeout, **params)

    def _response(self, method, url, body, read, timeout, *, headers=None, pressed=None, **params):
        """JSON and byte reads share refresh and quota handling; transport errors propagate unchanged. `pressed`: one of
        the two writes that follow only the operator's press on a card, made by their own methods above (no
        keyword of a caller of post or upload can stand for it)."""
        if not (pressed is _PRESSED and method == "POST" and (url == GMAIL_DRAFT_SEND or url.startswith(GOOGLE_DOCS + "/"))):
            check_gmail_write(method, url)
            check_drive_write(method, url)
        drive_create = method == "POST" and url == DRIVE_CREATE
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}, doseq=True)
        refreshed, waited, attempt = False, 0.0, 0
        while True:
            req = urllib.request.Request(url + (f"?{query}" if query else ""),
                                         data=body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None,
                                         method=method,
                                         headers={"Content-Type": "application/json", **(headers or {})})
            auth = f"Bearer {self.token()}"
            if drive_create:
                req.add_unredirected_header("Authorization", auth)
            else:
                req.add_header("Authorization", auth)
            try:
                with urlopen(req, timeout=timeout) as resp:
                    return read(resp)
            except urllib.error.HTTPError as e:
                detail = _error_text(e)
                if e.code == 401 and not refreshed and not drive_create:   # the access token expired early: refresh once
                    self._token, refreshed = "", True
                    continue
                if not drive_create and _over_quota(e.code, detail):
                    attempt += 1
                    pause = _retry_after(e) or min(2.0 ** attempt, 30.0)
                    if waited + pause <= QUOTA_WAIT_S:
                        sleep(pause)
                        waited += pause
                        continue
                    raise ApiError(e.code, f"{detail} — Google's per-minute quota for {self.alias}, still exceeded "
                                           f"after waiting {waited:.0f} s; try again in a minute") from None
                if e.code == 403 and "insufficient authentication scopes" in detail.lower():
                    raise AccountError(f"Google account {self.alias!r}: its token lacks the scope this needs "
                                       f"({detail}); the operator runs `{login_command(self.alias)}` again",
                                       fix(self.alias, account(self.alias), secrets_env=self.secrets)) from None
                raise ApiError(e.code, detail) from None


# -- login: the operator's consent, once per account, for every scope ---------------------------------------------
def _signed_in_as(access_token: str, granted: set[str]) -> str:
    """The account the token belongs to, read with a scope it was granted: Gmail's profile, else the primary
    calendar (whose ID is the account's address), else Drive's `about`. A source whose API the client's project has not
    enabled (Google answers 403) gives way to the next one granted: a project set up for Calendar and Drive alone may
    still be granted a Gmail scope. When none answers, the last refusal is raised."""
    sources = [(GMAIL_PROFILE, lambda d: d.get("emailAddress")) if granted & {GMAIL, GMAIL_MODIFY} else None,
               (CALENDAR_PRIMARY, lambda d: d.get("id")) if CALENDAR in granted else None,
               (DRIVE_ABOUT, lambda d: (d.get("user") or {}).get("emailAddress")) if granted & {DRIVE, DRIVE_READONLY, DRIVE_FILE}
               else None]
    sources = [s for s in sources if s]
    if not sources:
        raise AccountError("Google granted no Gmail, Calendar or Drive scope: nothing saved")
    for i, (url, read) in enumerate(sources):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"})
        try:
            with urlopen(req, timeout=30) as resp:
                return str(read(json.load(resp)) or "")
        except urllib.error.HTTPError as e:
            if e.code != 403 or i == len(sources) - 1:
                raise


def login(alias: str, address: str, secrets_env: dict[str, str], client: str = "", open_url=None,
          timeout_s: int = 300, announce: bool = True) -> dict:
    """Run Google's consent flow for every scope in SCOPES with OAuth client `client` (default: the one named like
    the alias) on a loopback redirect, check the account is `address`, and keep its refresh token, the client that
    issued it and the scopes Google granted (the consent page lets the operator untick one). Nothing is saved unless
    every step succeeds. `announce`: print the sign-in line (the terminal's); `--json` hands the URL to `open_url`
    alone."""
    client = client or alias
    if not ALIAS_RE.match(alias or ""):
        raise AccountError(f"{alias!r} is not an alias: lowercase letters, digits, -, starting with a letter (e.g. work)")
    data = consent(address, client, SCOPES, secrets_env, open_url=open_url, timeout_s=timeout_s, announce=announce)
    _save_account(alias, data)
    return data


def instance_key_login(address: str, client: str, scope: str, secrets_env: dict[str, str], open_url=None,
                       timeout_s: int = 300) -> dict:
    """The consent flow for an instance's own Google account: one bundle from
    KEY_SCOPES, every scope in it granted or nothing saved (the consent page lets the operator untick one); never an
    operator account (checked before the browser opens and again on the address Google signed in). Returns the
    key's fields for core.store_google_key; nothing is stored here."""
    if scope not in KEY_SCOPES:
        raise AccountError(f"an instance's Google key may be granted {', '.join(KEY_SCOPES)}, not {scope!r}")
    if (address or "").casefold() in operator_addresses():
        raise AccountError(f"{address} is one of your own Google accounts (shaft google): an instance never holds it "
                           "as a key; grant it labels or calendars instead (shaft mail, shaft calendar)")
    urls, hosts = KEY_SCOPES[scope]
    data = consent(address, client, urls, secrets_env, open_url=open_url, timeout_s=timeout_s, incremental=False)
    if data["address"].casefold() in operator_addresses():
        raise AccountError(f"signed in as {data['address']}, one of your own Google accounts: nothing saved")
    missing = [SCOPE_NAMES.get(u, u) for u in urls if u not in scopes(data)]
    if missing:
        bundle = f"; {scope} needs all of {', '.join(SCOPE_NAMES[u] for u in urls)}" if len(urls) > 1 else ""
        raise AccountError(f"Google did not grant {', '.join(missing)} (it granted {data['scope'] or 'nothing'}"
                           f"{bundle}): nothing saved; log in again and leave every box ticked")
    return {"kind": "google", **data, "hosts": list(hosts)}


def _browser(client: str, secrets_env: dict[str, str], asked: dict, invite: str, open_url, timeout_s: int,
             announce: bool, stop: threading.Event | None = None) -> tuple[dict, dict]:
    """One trip through Google's page in the operator's browser, on a loopback redirect with PKCE and a state check:
    (the token answer, what the redirect carried)."""
    import webbrowser
    cid, secret = _client(client, secrets_env)
    got: dict = {}
    done = threading.Event()
    answer_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if "code" in q or "error" in q:
                with answer_lock:
                    if stop is None or not done.is_set():
                        got.update(q)
                        done.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("SHAFT: Google answered; you can close this tab.".encode())

    if stop is not None and stop.is_set():
        raise AccountError("Google sign-in was cancelled.")
    # A browser connection that has yet to send its request must not keep a cancelled listener open.
    server_type = SerialLocalServer if stop is None else LocalServer
    server = server_type(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.5 if stop is None else 0.1,), daemon=True).start()
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", **asked,
        "state": state, "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()})
    try:
        if announce:
            print(f"{invite} in the browser (it opens now; otherwise open this):\n{url}", flush=True)
        (open_url or webbrowser.open)(url)
        if stop is None:
            answered = done.wait(timeout_s)
        else:
            deadline = time.monotonic() + timeout_s
            while not stop.is_set() and (remaining := deadline - time.monotonic()) > 0:
                if done.wait(min(remaining, 0.1)):
                    break
            answered = done.is_set()
    finally:
        server.shutdown()
        server.server_close()
    if stop is not None and stop.is_set():
        raise AccountError("Google sign-in was cancelled.")
    if not answered:
        raise AccountError(f"no answer from the browser in {timeout_s} s: nothing saved")
    if got.get("state") != state:
        raise AccountError("the browser's answer does not match this login (state): nothing saved")
    if got.get("error"):
        raise AccountError(f"Google refused the login: {got['error']}: nothing saved")
    try:
        tok = _post_form(TOKEN_URL, {"client_id": cid, "client_secret": secret, "code": got["code"],
                                     "code_verifier": verifier, "grant_type": "authorization_code",
                                     "redirect_uri": redirect})
    except urllib.error.HTTPError as e:
        raise AccountError(f"Google refused the login code ({_error_text(e)}): nothing saved") from None
    return tok, got


def consent(address: str, client: str, wanted: tuple[str, ...], secrets_env: dict[str, str], open_url=None,
            timeout_s: int = 300, incremental: bool = True, announce: bool = True,
            stop: threading.Event | None = None) -> dict:
    """Google's consent flow with OAuth client `client` for `wanted` scopes, on a loopback redirect with PKCE and a
    state check, signed in as `address`: {address, client, refresh_token, scope, created}. `incremental` keeps
    scopes this client was granted before (an operator login); an instance key asks only for what it needs."""
    if "@" not in (address or ""):
        raise AccountError(f"{address!r} is not an email address")
    tok, _ = _browser(client, secrets_env, {"scope": " ".join(wanted), "login_hint": address, "access_type": "offline",
                                            "prompt": "consent",
                                            "include_granted_scopes": "true" if incremental else "false"},
                      f"Sign in as {address}", open_url, timeout_s, announce, stop=stop)
    if not tok.get("refresh_token"):
        raise AccountError("Google gave no refresh token (remove SHAFT's access at myaccount.google.com/permissions "
                           "and log in again): nothing saved")
    if not tok.get("scope"):
        raise AccountError("Google did not say which scopes it granted: nothing saved")
    granted = set(str(tok["scope"]).split())
    try:
        me = _signed_in_as(tok["access_token"], granted)
    except urllib.error.HTTPError as e:
        # typically the API is not enabled in the client's project ("Gmail API has not been used in project …")
        raise AccountError(f"Google would not say who signed in (HTTP {e.code}: {_error_text(e)}): nothing "
                           "saved") from None
    except OSError as e:
        raise AccountError(f"could not reach Google to check who signed in ({e}): nothing saved") from None
    if me.casefold() != address.casefold():
        raise AccountError(f"signed in as {me or 'an unknown account'}, not {address}: nothing saved")
    return {"address": me, "client": client, "refresh_token": tok["refresh_token"],
            "scope": " ".join(s for s in sorted(granted)), "created": datetime.now().isoformat(timespec="seconds")}


# -- choosing documents to edit: Google's own file picker ----------------------------------------------------------
# With drive.file alone, Google lets SHAFT change only the files it made and the ones the operator picks here. The
# picker is Google's consent page with `trigger_onepick`; it takes no other scope.
def pick_request(address: str, file: str = "") -> dict:
    """What a picker page asks for, beyond the client and the redirect. `file` shows that one document only."""
    return {"scope": DRIVE_FILE, "login_hint": address, "access_type": "online", "prompt": "consent",
            "trigger_onepick": "true", "allow_multiple": "true", "mimetypes": "application/vnd.google-apps.document",
            **({"file_ids": file} if file else {})}


def picked(answer: dict, tok: dict, address: str) -> list[str]:
    """The documents chosen, once Google says the operator's account chose them."""
    try:
        me = _signed_in_as(tok["access_token"], {DRIVE_FILE})
    except (urllib.error.HTTPError, OSError, KeyError) as e:
        raise AccountError(f"Google would not say who chose the documents ({type(e).__name__}): nothing granted") from None
    if me.casefold() != address.casefold():
        raise AccountError(f"chosen as {me or 'an unknown account'}, not {address}: nothing granted")
    files = [f for f in re.split(r"[,\s]+", str(answer.get("picked_file_ids") or "")) if re.fullmatch(r"[A-Za-z0-9_-]{10,}", f)]
    if not files:
        raise AccountError("no document was chosen")
    return files


def pick_documents(alias: str, secrets_env: dict[str, str], file: str = "", open_url=None, timeout_s: int = 300,
                   announce: bool = True) -> list[str]:
    """Open Google's file picker for an account already logged in, and return the IDs of the documents chosen. The
    login SHAFT keeps does not change; Google adds the documents to what SHAFT may edit with it."""
    saved = Account(alias, secrets_env).require(DRIVE_FILE)._saved()
    client = (saved.get("client") or alias).removesuffix(":web")
    tok, answer = _browser(client, secrets_env, pick_request(saved["address"], file),
                           f"Choose the documents as {saved['address']}", open_url, timeout_s, announce)
    return picked(answer, tok, saved["address"])

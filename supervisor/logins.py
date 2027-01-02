"""An instance's logins: a service that takes a user name and a password, used without the instance ever seeing the
password or the session. The user name is no secret: it is not masked.

A login is one entry of the instance's key store (core.read_secrets, `kind: "login"`), made in two steps by two people:

- The instance writes the *recipe* (broker tool `secret_login`): where to sign in, which field takes the user name and
  which the password (as typed or through one of TRANSFORMS), where the session token sits in the answer, and how later
  requests carry it. A recipe holds placeholders, never a value.
- The operator reads where the password would go and types the values, in the app (Settings › Keys) or with
  `shaft secret <name> login <key>`. That is the approval: it covers the hosts and the request that carries the password
  (`digest`), and a recipe that changes either waits, beside the one in use, until they approve it again.

A service may also want a one-time code (`{{code}}` in the recipe), which it sends when asked (`login.code`) or an
authenticator app shows. Only the operator starts that sign-in: a code is asked for when they save the login or press the
button (`send_code`), typed by them (`enter_code`) and never stored. When such a session ends the login waits for them:
no call of the instance ever makes the service send a code.

Then `http_request(auth=<key>)` works as with any key: the supervisor signs in, keeps the session in the store, adds it
to requests to the approved hosts and signs in again when it ends. The password, every form of it a recipe can send and
the tokens are masked in whatever goes back to the instance (`mask`); an answer to a sign-in is never shown, only its
shape (`shape`), which is enough to correct a recipe."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import http.client
import http.cookies
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from . import core

KIND = "login"
TRANSFORMS = {
    "md5": lambda v: hashlib.md5(v.encode()).hexdigest(),
    "sha1": lambda v: hashlib.sha1(v.encode()).hexdigest(),
    "sha256": lambda v: hashlib.sha256(v.encode()).hexdigest(),
    "base64": lambda v: base64.b64encode(v.encode()).decode(),
}
SHOWN_AS = {"md5": "MD5", "sha1": "SHA-1", "sha256": "SHA-256", "base64": "Base64"}
TYPED = {"username": "user name", "password": "password", "basic": "user name and password", "code": "one-time code"}
CREDENTIALS = ("username", "password", "basic")   # basic: base64(username:password), HTTP Basic's value
MADE = ("nonce", "code")     # known in a sign-in beside them: a random text, and the operator's one-time code
RECIPE_MAX = 8000
BEFORE_MAX = 4           # requests that prepare a sign-in
KEPT_SECRET = 12         # a value a preparing request gave is masked for good from this length: a shorter one is a word
VALUE_MAX = 1000
TOKEN_MIN, TOKEN_MAX = 6, 8000   # shorter is no session, and masking it would eat ordinary text
PART_MIN = 4             # in a cloud login a token may be one part of a credential
SEEN_MAX = 60            # past tokens still masked after a new sign-in
MIN_AGE_S = 60           # a session younger than this is not replaced: a wrong `expired` rule cannot sign in every call
TRIES = 3                # refused sign-ins in a row before the supervisor slows down
PAUSE_S = 600            # after HTTP 429 without a Retry-After
SLOW_S = 3600            # then one try an hour, so a wrong password never locks the operator's account
TIMEOUT_S = 30
ANSWER_MAX = 1_000_000
_PLACE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)((?:\s*\|\s*[a-z0-9]+)*)\s*\}\}")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")
_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_SAID = {"error", "err", "errmsg", "code", "msg", "message", "error_description", "error_code", "errorcode", "status",
         "detail", "reason", "success"}   # the fields of a refused sign-in whose value may be shown
MASKED = "[your key]"


class NotReady(PermissionError):
    """The login cannot be used now; the message says why and what to do, and holds no value."""


class NoAnswer(NotReady):
    """The service could not be reached to sign in: nothing is wrong with the login."""


class TooSoon(NotReady):
    """The service is not asked again yet: nothing is wrong with the login."""


class Changed(ValueError):
    """What the operator approved is not what waits for them now."""


def is_login(entry: dict | None) -> bool:
    return bool(entry) and entry.get("kind") == KIND


# -- the recipe --------------------------------------------------------------------------------------------------------
def _places(value) -> list[tuple[str, tuple[str, ...]]]:
    """Every placeholder in a text, object or list: (name, transforms). A malformed one is refused."""
    if isinstance(value, dict):
        for k in value:
            if "{{" in str(k):
                raise ValueError("a placeholder goes in a value, not in a field's name")
        return [p for v in value.values() for p in _places(v)]
    if isinstance(value, list):
        return [p for v in value for p in _places(v)]
    if not isinstance(value, str):
        return []
    if "{{" in _PLACE.sub("", value):
        raise ValueError("a placeholder is written {{name}} or {{name|md5}}")
    out = []
    for m in _PLACE.finditer(value):
        how = tuple(t.strip() for t in m[2].split("|") if t.strip())
        if bad := [t for t in how if t not in TRANSFORMS]:
            raise ValueError(f"unknown transform {bad[0]!r}: use {', '.join(TRANSFORMS)}")
        if len(how) > 3:
            raise ValueError("at most 3 transforms on one placeholder")
        if how.count("base64") + (m[1] == "basic") > 1:   # can be undone, and masking looks for it once
            raise ValueError("a value is put in Base64 at most once")
        out.append((m[1], how))
    return out


def _render(value, values: dict[str, str]):
    if isinstance(value, dict):
        return {k: _render(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_render(v, values) for v in value]
    if not isinstance(value, str):
        return value

    def fill(m) -> str:
        text = values[m[1]]
        for how in (t.strip() for t in m[2].split("|") if t.strip()):
            text = TRANSFORMS[how](text)
        return text
    return _PLACE.sub(fill, value)


def _fields(what: str, given, flat: bool = True) -> dict:
    if given in (None, ""):
        return {}
    if not isinstance(given, dict):
        raise ValueError(f"{what} must be an object")
    if flat and not all(isinstance(v, (str, int, float, bool)) for v in given.values()):
        raise ValueError(f"{what} takes plain values")
    return {str(k): (v if not flat or isinstance(v, str) else json.dumps(v)) for k, v in given.items()}


def _headers(what: str, given) -> dict:
    out = _fields(what, given)
    for k, v in out.items():
        if not _HEADER.fullmatch(k) or k.lower() in ("host", "content-length", "transfer-encoding", "connection",
                                                     "accept-encoding"):
            raise ValueError(f"{what}: {k!r} is not a header you can set")
        if not re.fullmatch(r"[ -~]*", v):
            raise ValueError(f"{what}: {k} must be printable ASCII")
    return out


def _known(what: str, given: dict, keys: set[str]) -> None:
    if extra := sorted(set(given) - keys):
        raise ValueError(f"{what} does not take {', '.join(extra)}; it takes {', '.join(sorted(keys))}")


def _request(what: str, given, hosts: list[str], known: set[str], main: bool = False) -> dict:
    """One checked request of a sign-in. Those around the main one may be a GET, keep values of their answer for the
    requests after them (`keep`) and say how an answer shows that it worked (`ok`)."""
    if not isinstance(given, dict):
        raise ValueError(f"{what} must be an object")
    _known(what, given, {"url", "method", "headers", "query", "form", "json"} | (set() if main else {"keep", "ok"})
           | ({"before", "code"} if main else set()))
    url = str(given.get("url") or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        raise ValueError(f"{what}.url is not a web address") from None
    if parts.scheme not in ("https", "http") or not host or "@" in parts.netloc or "{{" in url \
            or not re.fullmatch(r"[!-~]+", url):
        raise ValueError(f"{what}.url must be a plain https address, with no value or placeholder in it")
    if not core.key_allows({"hosts": hosts}, host):
        raise ValueError(f"{what}.url is on {host}, which is not among hosts")
    method = str(given.get("method") or "POST").upper()
    methods = ("POST", "PUT", "PATCH") if main else ("GET", "POST", "PUT", "PATCH")
    if method not in methods:
        raise ValueError(f"{what}.method must be {', '.join(methods[:-1])} or {methods[-1]}")
    query = _fields(f"{what}.query", given.get("query"))
    form, body = _fields(f"{what}.form", given.get("form")), _fields(f"{what}.json", given.get("json"), flat=False)
    if form and body:
        raise ValueError(f"give {what}.form or {what}.json, not both")
    if method == "GET" and (form or body):
        raise ValueError(f"{what} is a GET: it takes query, not form or json")
    name = core._key_host(host)                  # what is approved and shown is where it goes, however it was spelt
    name = f"[{name}]" if ":" in name else name
    url = urllib.parse.urlunsplit(parts._replace(netloc=name + (f":{parts.port}" if parts.port else "")))
    out = {"url": url, "method": method, "headers": _headers(f"{what}.headers", given.get("headers")),
           **({"query": query} if query else {}), **({"form": form} if form else {}), **({"json": body} if body else {})}
    if bad := sorted({n for n, _ in _places(_parts(out))} - known):
        raise ValueError(f"{what} uses {{{{{bad[0]}}}}}: it can use {', '.join(sorted(known))}")
    if keep := _fields(f"{what}.keep", given.get("keep")):
        for n, where in keep.items():
            if not _NAME.fullmatch(n) or n in known or n in MADE:
                raise ValueError(f"{what}.keep: {n!r} is not a new name (lowercase letters, digits, _)")
            if not where.strip():
                raise ValueError(f"{what}.keep.{n} needs a path, e.g. data.key")
        out["keep"] = keep
    if given.get("ok") not in (None, "", {}):
        out["ok"] = _rule(f"{what}.ok", given["ok"], '{"path": "code", "values": [200]}')
    return out


def _rule(what: str, given, example: str) -> dict:
    """Values of one field of an answer that mean something."""
    if not isinstance(given, dict) or not isinstance(given.get("path"), str) or not given["path"].strip() \
            or not isinstance(given.get("values"), list) or not given["values"]:
        raise ValueError(f"{what} is {example}")
    _known(what, given, {"path", "values"})
    return {"path": given["path"].strip(), "values": [str(v) for v in given["values"]]}


def _matches(rule: dict, data) -> bool:
    value = at(data, rule["path"])
    return value is not None and not isinstance(value, (dict, list)) and str(value) in rule["values"]


def _parts(request: dict) -> list:
    return [request.get(k) for k in ("headers", "query", "form", "json")]


def _requests(login: dict) -> list[dict]:
    """Every request of a sign-in, in the order they are sent."""
    return [*([login["code"]] if login.get("code") else []), *login.get("before", []), login]


def _by_code(login: dict) -> bool:
    return any(n == "code" for r in (*login.get("before", []), login) for n, _ in _places(_parts(r)))


def by_code(rec: dict) -> bool:
    """Whether signing in takes a one-time code, which only the operator can give."""
    return bool(rec["login"]) and _by_code(rec["login"])


def recipe(hosts, login=None, tokens=None, send=None, lifetime=None, expired=None, mqtt=None, account=None) -> dict:
    """A checked recipe, {hosts, login, tokens, send, lifetime, expired}, or a ValueError saying what to correct. One
    with `mqtt` is for a cloud service's devices (supervisor/cloud.py): no web request of the instance uses it."""
    hosts = [hosts] if isinstance(hosts, str) else hosts
    hosts = [h for h in hosts if not isinstance(h, str) or h.strip()] if isinstance(hosts, (list, tuple)) else []
    if not hosts:
        raise ValueError("a login needs at least one host it may be sent to")
    hosts = sorted({core._key_host(h) for h in hosts})
    signin = None
    if login not in (None, "", {}):
        if not isinstance(login, dict):
            raise ValueError("login must be an object")
        ask, before = login.get("code"), login.get("before") or []
        if not isinstance(before, list) or len(before) > BEFORE_MAX:
            raise ValueError(f"login.before is a list of at most {BEFORE_MAX} requests")
        known = {*CREDENTIALS, "nonce"}
        if ask not in (None, "", {}):
            ask = _request("login.code", ask, hosts, known)
            known |= set(ask.get("keep", ()))
        known.add("code")
        rows = []
        for i, row in enumerate(before):
            rows.append(_request(f"login.before[{i}]", row, hosts, known))
            known |= set(rows[-1].get("keep", ()))
        main = {k: v for k, v in login.items() if k not in ("code", "before")}
        signin = {**_request("login", main, hosts, known, main=True), **({"before": rows} if rows else {}),
                  **({"code": ask} if ask else {})}
        used = {n for r in _requests(signin) for n, _ in _places(_parts(r))}
        if ask and not _by_code(signin):
            raise ValueError("login.code asks for a code, but the sign-in never uses {{code}}")
        if not used & {"password", "basic", "code"}:
            raise ValueError("login never uses {{password}}")
    tokens = _fields("tokens", tokens)
    if bool(signin) != bool(tokens):
        raise ValueError("login and tokens go together: tokens says where the session sits in the sign-in's answer")
    for name, where in tokens.items():
        if not _NAME.fullmatch(name) or name in CREDENTIALS:
            raise ValueError(f"tokens: {name!r} is not a name you can use")
        if not where.strip():
            raise ValueError(f"tokens.{name} needs a path, e.g. result.session.id")
    if mqtt not in (None, "", {}):
        from . import cloud_format
        if not signin or not all(r["url"].startswith("https:") for r in _requests(signin)):
            raise ValueError("a login with mqtt needs login, over https, and tokens")
        if send not in (None, "", {}) or expired not in (None, "", {}):
            raise ValueError("a login with mqtt takes no send or expired: its messages are the actions of mqtt")
        mqtt = cloud_format.check(mqtt, set(tokens))
        if local := [h for h in hosts if cloud_format.local_name(h)]:
            raise ValueError(f"{local[0]} is a local name: a login with mqtt uses only public hosts")
        for step in mqtt["steps"]:
            if not core.key_allows({"hosts": hosts}, urllib.parse.urlsplit(step["url"]).hostname or ""):
                raise ValueError(f"mqtt: {step['url'][:200]} is on a host that is not among hosts")
    else:
        mqtt = None
    if not isinstance(send, dict) and not mqtt:
        raise ValueError("send must say how your requests carry it: {\"headers\": {…}}, query or body")
    send = send or {}
    _known("send", send, {"headers", "query", "body"})
    send = {k: v for k, v in {"headers": _headers("send.headers", send.get("headers")),
                              "query": _fields("send.query", send.get("query")),
                              "body": _fields("send.body", send.get("body"))}.items() if v}
    allowed = set(tokens) if signin else set(CREDENTIALS)
    used = {n for n, _ in _places(send)}
    if bad := sorted(used - allowed):
        raise ValueError(f"send uses {{{{{bad[0]}}}}}: after a sign-in it can use only {', '.join(tokens)}" if signin
                         else f"send uses {{{{{bad[0]}}}}}: without a sign-in it can use {', '.join(CREDENTIALS)}")
    if not used - {"username"} and not mqtt:
        names = tokens if signin else ["password"]
        raise ValueError("send never uses " + " or ".join(f"{{{{{t}}}}}" for t in names))
    if lifetime not in (None, ""):
        if isinstance(lifetime, bool) or not isinstance(lifetime, (int, float, str)) or (
                not isinstance(lifetime, str) and not 0 < lifetime < 10 ** 9):
            raise ValueError("lifetime is seconds, or the path of the seconds in the sign-in's answer")
    if expired not in (None, "", {}):
        expired = _rule("expired", expired, '{"path": "error.code", "values": [5]}')
    out = {"hosts": hosts, "login": signin, "tokens": tokens, "send": send, "lifetime": lifetime or None,
           "expired": expired or None}
    if account is not None:
        if not isinstance(account, str) or not core.SECRET_NAME_RE.fullmatch(account):
            raise ValueError("Use the name of an account saved in Keys.")
        out["account"] = account
    if len(json.dumps(out)) > RECIPE_MAX:
        raise ValueError(f"the recipe is over {RECIPE_MAX} characters")
    if mqtt:
        out["mqtt"] = mqtt
    return out


def digest(rec: dict) -> str:
    """What the operator approves: the hosts, and every request that carries what they typed. Where the token sits, how
    long it lasts and how it is sent back to those hosts can be corrected without asking them again. With `mqtt` they
    approve every word: it says what a device can be told."""
    held = rec if rec.get("mqtt") else [rec["hosts"], rec["login"] or rec["send"]]
    if rec.get("account") and not rec.get("mqtt"):
        held.append(rec["account"])
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()[:32]


def _carriers(rec: dict) -> list[dict]:
    """What carries the operator's values: the requests of the sign-in, or every request when there is none."""
    return _requests(rec["login"]) if rec["login"] else [rec["send"]]


def needs(rec: dict) -> list[str]:
    """What the operator is asked for: username, password or both."""
    if rec.get("account"):
        return []
    names = {n for r in _carriers(rec) for n, _ in _places(_parts(r) if rec["login"] else r)}
    return [n for n in ("username", "password") if n in names or "basic" in names]


def uses(rec: dict) -> list[str]:
    """Where each value goes, one line each, for the operator."""
    from .action_ticket import reveal

    def inside(text) -> str:    # a line end or a closing quote of its own would pass for the end of the value
        return str(text).replace("\n", "[U+000A]").replace("”", "[U+201D]")
    label = {"headers": "header", "form": "form field", "json": "field", "query": "address parameter", "body": "field"}
    out = []

    def walk(kind: str, name: str, value) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(kind, f"{name}.{k}" if name else str(k), v)
        elif isinstance(value, list):
            for v in value:
                walk(kind, name, v)
        else:
            for n, how in _places(value):
                if not (what := TYPED.get(n)):
                    continue                     # not something they type
                as_ = " then ".join(["Base64"] * (n == "basic") + [SHOWN_AS[h] for h in how]) or "as typed"
                alone = _PLACE.fullmatch(value.strip()) or value == "Basic {{basic}}"
                around = "" if alone else f", inside “{inside(value)}”"
                out.append(f"{what}, {as_}, in the {label[kind]} “{inside(name)}”{around}{to}")
    for part in _carriers(rec):
        to = "" if part is rec["login"] or not rec["login"] else f", to {part['url']}"
        for kind in label:
            walk(kind, "", part.get(kind) or {})
    return list(map(reveal, out))


# -- the store ---------------------------------------------------------------------------------------------------------
def propose(root: Path, key: str, rec: dict) -> str:
    """Keep the instance's recipe. Returns "waiting" (the operator must fill it in or approve the change), "updated"
    (only what needs no approval changed) or "same"."""
    if not isinstance(key, str) or not core.SECRET_NAME_RE.fullmatch(key):
        raise ValueError("a key name is lowercase letters, digits, - or _ (e.g. petshop)")
    said = "same"

    def put(store: dict):
        from . import accounts
        nonlocal said
        if rec.get("account") and accounts._get(store, rec["account"]) is None:
            raise ValueError("This instance has no usable account with that name.")
        entry = store.get(key)
        if entry is not None and not is_login(entry):
            raise ValueError(f"{key!r} is already another key of yours: choose another name, or delete it first")
        if entry is None or not sound(entry):
            entry = {"kind": KIND, "hosts": [], "created": datetime.now().isoformat(timespec="seconds")}
        live = entry.get("recipe")
        if live and digest(live) == digest(rec):
            if live == rec and "proposed" not in entry:
                return False
            said = "updated" if live != rec else "same"
            if live != rec:
                _drop_session(entry)
            entry["recipe"] = rec
            entry.pop("proposed", None)
        else:
            said = "waiting"
            if entry.get("proposed") == rec:
                return False
            entry["proposed"] = rec
        store[key] = entry
        return True
    core._change_secrets(root, put)
    return said


def fill(root: Path, key: str, username: str, password: str, approved: str) -> None:
    """The operator's values for the recipe they were shown (`approved`, its digest). A blank value keeps the stored
    one, so approving a changed recipe needs no retyping."""
    username, password = _typed("user name", username).strip(), _typed("password", password)

    def put(store: dict) -> None:
        entry = store.get(key)
        if not is_login(entry) or not sound(entry):
            raise KeyError(key)
        rec = entry.get("proposed") or entry["recipe"]
        if digest(rec) != approved:
            raise Changed("What this login asks for has just changed. Look at it again.")
        saved = None
        if account := rec.get("account"):
            from . import accounts
            if username or password:
                raise ValueError("Leave the user name and password blank to approve this account login.")
            saved = accounts._get(store, account)
            if saved is None:
                raise ValueError("This instance has no usable account with that name.")
            if saved["state"] == "new":          # about to be sent: from here only the operator deletes it
                saved["state"] = "used"
        if not rec.get("mqtt") or rec != entry.get("recipe"):   # chosen for another recipe: never back by itself
            entry.pop("devices", None)
            entry.pop("grant", None)
        before = [entry.get(k) for k in ("recipe", "username", "password")]
        entry["recipe"], entry["hosts"] = rec, rec["hosts"]
        entry["filled"] = os.urandom(8).hex()    # a sign-in still under way with the old values is not kept (_record)
        entry.pop("proposed", None)
        if saved is not None:
            entry.update(username=saved["username"], password=saved["password"])
        else:
            for name, value in (("username", username), ("password", password)):
                if value:
                    entry[name] = value
                if name not in needs(rec):
                    entry.pop(name, None)
                elif not entry.get(name):
                    raise ValueError(f"The {'user name' if name == 'username' else 'password'} is missing.")
        _drop_session(entry)
        if before != [entry.get(k) for k in ("recipe", "username", "password")]:   # else the code they were sent is good
            _drop_pending(entry)
        for k in ("refused", "tried", "problem", "answer", "retry_at", "steps_failed", "steps_tried", "server_refused"):
            entry.pop(k, None)
    core._change_secrets(root, put)


def account_changed(entry, saved):
    entry.update(username=saved["username"], password=saved["password"], filled=os.urandom(8).hex())
    _drop_session(entry)
    _drop_pending(entry)
    for k in ("refused", "tried", "problem", "answer", "retry_at", "steps_failed", "steps_tried", "server_refused"):
        entry.pop(k, None)


def account_removed(entry):
    _drop_session(entry)
    _drop_pending(entry)
    entry.setdefault("proposed", entry.pop("recipe"))
    for k in ("username", "password", "filled", "grant", "devices"):
        entry.pop(k, None)
    entry["hosts"] = []


def _typed(what: str, value) -> str:
    value = "" if value is None else value
    if not isinstance(value, str) or len(value) > VALUE_MAX or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value):
        raise ValueError(f"The {what} must be one line of at most {VALUE_MAX} characters.")
    return value


def _drop_session(entry: dict) -> None:
    """End the session; its tokens stay masked (`seen`)."""
    old = cloud_values(entry)
    old = [*(entry.pop("session", None) or {}).get("tokens", {}).values(), *old]
    if old:
        entry["seen"] = [*old, *[t for t in entry.get("seen", []) if t not in old]][:SEEN_MAX]


def _drop_pending(entry: dict) -> None:
    """Forget the code that was asked for; what its answer gave stays masked."""
    _keep_masked(entry, (entry.pop("pending", None) or {}).get("kept", {}).values())


def _keep_masked(entry: dict, values) -> None:
    """Values a request around the sign-in gave, masked from now on where they are long enough to be secrets."""
    if kept := [v for v in values if len(v) >= KEPT_SECRET]:
        entry["seen"] = list(dict.fromkeys([*kept, *entry.get("seen", [])]))[:SEEN_MAX]


def cloud_values(entry: dict) -> list[str]:
    """What a cloud login keeps beside its tokens: the values its steps found and each device's own."""
    held = (entry.get("session") or {}).get("cloud") or {}
    return [*(held.get("kept") or {}).values(), *(v for d in held.get("devices") or [] for v in d["keep"].values())]


def sound(entry: dict) -> bool:
    """Whether a stored login has what its uses read: one damaged entry must not hide the other keys."""
    recipes = [entry[k] for k in ("recipe", "proposed") if k in entry]
    return bool(recipes) and isinstance(entry.get("hosts"), list) and all(
        isinstance(r, dict) and isinstance(r.get("hosts"), list) and isinstance(r.get("send"), dict)
        and isinstance(r.get("tokens"), dict) and isinstance(r.get("mqtt") or {}, dict) and {"login", "lifetime", "expired"} <= set(r) for r in recipes)


def state(entry: dict) -> str:
    """"waiting" (never filled in), "changed" (in use, and a new recipe waits), "code" (it waits for a one-time code),
    "failed" (the last sign-in did not work) or "ready"."""
    if not entry.get("recipe"):
        return "waiting"
    if entry.get("proposed"):
        return "changed"
    if by_code(entry["recipe"]) and not _live(entry):
        return "code"
    return "failed" if entry.get("problem") else "ready"


def shown(entry: dict) -> dict:
    """What the operator's apps show of a login: never a password or a token."""
    if not sound(entry):
        return {"state": "failed", "needs": [], "uses": [], "digest": "", "hosts": [], "url": None,
                "problem": "What is stored for this login is damaged. Delete it, then ask for it to be set up again."}
    rec = entry.get("proposed") or entry["recipe"]
    return {"state": state(entry), "needs": needs(rec), "uses": uses(rec), "digest": digest(rec),
            "hosts": rec["hosts"], "url": rec["login"]["url"] if rec["login"] else None,
            "problem": entry.get("problem"),
            **({"account": rec["account"]} if rec.get("account") else {}),
            **({"code": {"sends": bool(rec["login"].get("code")), "sent": bool(entry.get("pending"))}} if by_code(rec) else {}),
            **({"cloud": cloud} if (cloud := _cloud().shown(entry)) else {})}


def _cloud():
    from . import cloud                          # imported here: it is built on this module
    return cloud


def describe(key: str, entry: dict) -> str:
    """One line for the instance (secret_list) and the terminal."""
    if not sound(entry):
        return f"{key}: login · what is stored for it is damaged: delete it (secret_delete) and set it up again"
    now = state(entry)
    rec = entry.get("recipe") or entry["proposed"]
    line = f"{key}: login · hosts {', '.join(rec['hosts'])} · "
    if now == "waiting":
        if account := rec.get("account"):
            return line + f"uses account {account} · waiting for the operator's approval (your settings › Keys in the app)"
        return line + "waiting for the operator to fill it in (your settings › Keys in the app)"
    if now == "changed":
        return line + "in use as it was; your changed recipe waits for the operator (your settings › Keys in the app)"
    if now == "code":
        return line + "needs a one-time code: only the operator can enter it (your settings › Keys in the app)" + (
            f" · the last try did not work: {entry['problem']}" if entry.get("problem") else "") + (
            f" · the answer's shape: {entry['answer']}" if entry.get("answer") else "")
    if now == "failed":
        return line + f"the last sign-in did not work: {entry['problem']}" + (
            f" · the answer's shape: {entry['answer']}" if entry.get("answer") else "")
    return line + (offered if (offered := _cloud().offered(entry)) else "ready")


# -- masking -----------------------------------------------------------------------------------------------------------
def secrets_of(entry: dict) -> set[str]:
    """Every value of a login that must not be shown: the password, each form a recipe can send, the tokens."""
    out: set[str] = set()
    password = entry.get("password") or ""
    if password:
        out.add(password)
        out |= {f(password) for f in TRANSFORMS.values()}
        out.add(TRANSFORMS["base64"](f"{entry.get('username', '')}:{password}"))
        for rec in (entry.get("recipe"), entry.get("proposed")) if sound(entry) else ():   # the chains a recipe uses
            for n, how in _places([_parts(r) if rec["login"] else r for r in _carriers(rec)] if rec else []):
                if n in ("password", "basic"):
                    out.add(_render("{{" + "|".join((n, *how)) + "}}", _credentials(entry)))
    recipes = [rec for rec in (entry.get("recipe"), entry.get("proposed")) if rec and rec["login"]] if sound(entry) else []
    chains = {how for rec in recipes for r in _requests(rec["login"]) for n, how in _places(_parts(r))
              if how and n not in (*CREDENTIALS, "nonce")}      # how a code or a kept value is sent
    pending = [v for v in (entry.get("pending") or {}).get("kept", {}).values() if len(v) >= KEPT_SECRET]
    for token in [*((entry.get("session") or {}).get("tokens") or {}).values(), *cloud_values(entry), *pending,
                  *entry.get("seen", [])]:
        out |= {token, *(f(token) for f in TRANSFORMS.values())}
        out |= {_render("{{value|" + "|".join(how) + "}}", {"value": token}) for how in chains}
        for rec in recipes:
            for n, how in _places(rec["send"]):
                if n in rec["tokens"]:
                    out.add(_render("{{" + "|".join((n, *how)) + "}}", {n: token}))
    return {v for v in out if v}


def _forms(value: str) -> set[str]:
    """A value as an answer may spell it: raw, in JSON, in an address, in HTML."""
    escaped = json.dumps(value)[1:-1]
    plain = json.dumps(value, ensure_ascii=False)[1:-1]
    out = {value, plain, html.escape(value), html.escape(value).replace("&#x27;", "&#39;").replace("&quot;", "&#34;"),
           html.escape(value, quote=False)}
    for text in (escaped, plain):                # some writers escape / and <>& too
        web = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        out |= {text, text.replace("/", "\\/"), web, web.replace("/", "\\/")}
    return out | {urllib.parse.quote(value, safe=""), urllib.parse.quote(value), urllib.parse.quote_plus(value)}


_HEX = re.compile(rb"\\\\u[0-9a-f]{4}|%[0-9A-F]{2}")   # an escape in a pattern: its hex is matched in either case


def _spelled(value: str) -> bytes | None:
    """A pattern for a value whose signs are each escaped or not, as JSON, an address, HTML or a quoted error may do
    (`-` as \\u002d, `'` as \\'): _forms has only what the usual writers do. None for letters and digits alone."""
    if re.fullmatch(r"[A-Za-z0-9]*", value):
        return None
    out = []
    for ch in value:
        raw = re.escape(ch.encode(errors="surrogateescape"))
        if ch.isascii() and ch.isalnum():
            out.append(raw)
            continue
        units = ch.encode("utf-16-be", "surrogatepass")
        ways = [raw, b"".join(b"\\\\u" + units[i:i + 2].hex().encode() for i in range(0, len(units), 2)),
                b"".join(b"%%%02x" % b for b in ch.encode(errors="surrogateescape")),
                b"&#0*%d;" % ord(ch), b"&#x0*%x;" % ord(ch)]
        out.append(b"(?i:" + b"|".join(ways + ([b"\\\\" + raw] if ch.isascii() else [])) + b")")
    return b"".join(out)


def _pattern(values: set[str], charset: str = "") -> re.Pattern[bytes] | None:
    """What masks these values in bytes, in the charsets an answer may use."""
    forms = {f for v in values for f in _forms(v)} | {v.upper() for v in values if re.fullmatch(r"[0-9a-f]{32,64}", v)}
    found = set()
    for name in ("utf-8", "latin-1", "utf-16-le", "utf-16-be", charset):
        for f in forms if name else ():
            with contextlib.suppress(UnicodeError, LookupError):   # it cannot be written in that charset
                found.add(f.encode(name))
    parts = [_HEX.sub(lambda m: b"(?i:" + m[0] + b")", re.escape(f)) for f in sorted(found, key=len, reverse=True)]
    parts += [p for v in sorted(values, key=len, reverse=True) if (p := _spelled(v))]
    return re.compile(b"|".join(parts)) if parts else None


def mask_text(entry: dict, text: str) -> str:
    pattern = _pattern(secrets_of(entry))
    raw = text.encode(errors="surrogateescape")
    return pattern.sub(MASKED.encode(), raw).decode(errors="replace") if pattern else text


def masked(entry: dict, headers, raw: bytes) -> tuple[http.client.HTTPMessage, bytes]:
    """An answer without the login's values, in its headers and its body, and without a new token the service put where
    a recipe finds one."""
    given, data = _message(headers), _json(raw)
    values = secrets_of(entry)
    for rec in (entry.get("recipe"), entry.get("proposed")):
        for where in ((rec or {}).get("tokens") or {}).values():
            values |= {t for t in [_token(where, given, data)] if t}
    charset = re.search(r"charset=\"?([\w-]+)", given.get("Content-Type") or "")
    pattern = _pattern(values, charset[1] if charset else "")
    if not pattern:
        return given, raw
    out = http.client.HTTPMessage()
    for k, v in given.items():
        if pattern.search(k.encode("latin-1", "replace")):
            continue                             # a value in the header's name
        # http.client reads header bytes as Latin-1: masked as those bytes
        out[k] = pattern.sub(MASKED.encode(), str(v).encode("latin-1", "replace")).decode("latin-1")
    return out, pattern.sub(MASKED.encode(), raw)


def packed(headers) -> bool:
    """Whether an answer is compressed: its values cannot be found in it to mask them. Any header line counts, in any
    case (a replay's headers are a plain dict)."""
    return any(v.strip().lower() not in ("", "identity") for v in _message(headers).get_all("Content-Encoding", []))


def _message(headers) -> http.client.HTTPMessage:
    if isinstance(headers, http.client.HTTPMessage):
        return headers
    out = http.client.HTTPMessage()
    for k, v in headers.items() if headers else ():
        out[k] = v
    return out


# -- answers -----------------------------------------------------------------------------------------------------------
def _json(raw: bytes):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def at(data, path: str):
    """The value at a dotted path (`result.session.id`, `items.0.token`), or None."""
    for part in path.strip().split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _token(where: str, headers, data, least: int = TOKEN_MIN) -> str:
    kind, _, name = where.partition(":")
    if kind == "header" and name:
        value = headers.get(name.strip()) if headers else None
    elif kind == "cookie" and name:
        value = None
        for line in (headers.get_all("Set-Cookie") or []) if headers else []:
            jar = http.cookies.SimpleCookie()
            with contextlib.suppress(http.cookies.CookieError):
                jar.load(line)
            if name.strip() in jar:
                value = jar[name.strip()].value
    else:
        value = at(data, where)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    value = str(value)
    return value if least <= len(value) <= TOKEN_MAX and re.fullmatch(r"[ -~]+", value) else ""


def shape(data, clean=str, depth: int = 0) -> str:
    """An answer's fields and their types, never a value. `clean` masks a name before it is cut."""
    if isinstance(data, dict):
        if depth >= 5:
            return "{…}"
        rows = [f"{clean(str(k))[:40]}: {shape(v, clean, depth + 1)}" for k, v in list(data.items())[:30]]
        return "{" + ", ".join(rows) + (", …" if len(data) > 30 else "") + "}"
    if isinstance(data, list):
        return f"[{shape(data[0], clean, depth + 1)}]" if data else "[]"
    return {str: "text", bool: "true/false", int: "number", float: "number", type(None): "null"}[type(data)]


def _said(data, clean=str, depth: int = 0) -> list[str]:
    """What a refused sign-in says for itself: the fields named like an error, masked and then cut."""
    out = []
    if isinstance(data, dict) and depth < 4:
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                out += _said(v, clean, depth + 1)
            elif str(k).lower() in _SAID and v not in (None, ""):
                out.append(f"{k} {clean(str(v))[:200]}")
    elif isinstance(data, list) and data:
        out += _said(data[0], clean, depth + 1)
    return out[:4]


def ended(rec: dict, status: int, raw: bytes) -> bool:
    """Whether an answer says the session is over. When a new one takes the operator's code, a recipe's own rule is the
    only sign: a 401 for some other reason must not cost them one."""
    rule = rec.get("expired")
    if status == 401 and not (rule and by_code(rec)):
        return True
    return bool(rule) and _matches(rule, _json(raw))


# -- signing in --------------------------------------------------------------------------------------------------------
def _credentials(entry: dict) -> dict[str, str]:
    user, password = entry.get("username", ""), entry.get("password", "")
    return {"username": user, "password": password, "basic": TRANSFORMS["base64"](f"{user}:{password}")}


def _header_values(headers: dict[str, str]) -> dict[str, str]:
    for k, v in headers.items():
        if not re.fullmatch(r"[ -~]*", v):       # http.client would put the value in its own error
            raise NotReady(f"the header {k} cannot carry this value: it is not plain ASCII")
    return headers


def _live(entry: dict) -> dict | None:
    """The stored session, unless its lifetime is over."""
    s = entry.get("session")
    return s if s and s.get("tokens") and time.time() < s.get("until", math.inf) else None


@contextlib.contextmanager
def _one_at_a_time(root: Path, key: str):
    """One sign-in at a time for a login, across processes: many services end the first session when a second starts."""
    import fcntl
    locks = core.SUP_DIR / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(f"{Path(root).resolve()}\0{key}".encode()).hexdigest()[:16]
    with (locks / f"login-{name}.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def plain_http_allowed(name: str, url: str) -> bool:
    """https anywhere; http only to a tailnet host the operator granted the instance (its traffic is encrypted)."""
    return urllib.parse.urlsplit(url).scheme == "https" or _granted(name, url) is not None


def _granted(name: str, url: str) -> tuple[str, int] | None:
    from . import broker
    parts = urllib.parse.urlsplit(url)
    target = ((parts.hostname or "").rstrip("."), parts.port or (443 if parts.scheme == "https" else 80))
    return target if target in broker.TAILNET_GRANTS.get(name, ()) else None


def _stored(root: Path, key: str) -> dict:
    """The login as it is now, filled in, or NotReady."""
    entry = core.read_secrets(root).get(key)
    if not is_login(entry):
        raise NotReady(f"you have no login named {key!r}")
    if not sound(entry):
        raise NotReady(f"what is stored for login {key!r} is damaged: delete it and set it up again")
    if not entry.get("recipe"):
        raise NotReady(f"login {key!r} waits for the operator to fill it in: your settings › Keys in the app")
    return entry


def _paused(key: str, entry: dict) -> None:
    if (wait := entry.get("retry_at", 0) - time.time()) > 0:
        raise TooSoon(f"the service asked for a pause before the next sign-in: login {key!r} can be used again in "
                      f"{math.ceil(wait / 60)} min")


def session(name: str, root: Path, key: str, ended_at: float | None = None) -> dict:
    """The login's entry with a session that can be used, signing in when there is none. `ended_at`: the sign-in time
    of the session a request has just been told is over. Raises NotReady, whose message holds no value."""
    def usable(entry: dict) -> bool:
        s = _live(entry)
        return s is not None and (ended_at is None or s["at"] > ended_at)

    entry = _stored(root, key)
    if not entry["recipe"]["login"] or usable(entry):
        return entry
    with _one_at_a_time(root, key):
        entry = _stored(root, key)                     # another run may have signed in while this one waited
        if not entry["recipe"]["login"] or usable(entry):
            return entry
        if by_code(entry["recipe"]):
            if _live(entry):                     # `ended_at`: the service says it is over
                _end(root, key, entry)
            raise NotReady(f"login {key!r} needs a one-time code: only the operator can enter it, in your settings › Keys "
                           "in the app. Tell them it waits there; never ask for the code in chat")
        _paused(key, entry)
        if entry.get("refused", 0) >= TRIES and time.time() - entry.get("tried", 0) < SLOW_S:
            raise NotReady(f"the service refused login {key!r} {entry['refused']} times ({entry.get('problem', '')}); "
                           "the supervisor now tries once an hour, or as soon as the operator saves it again in your "
                           f"settings › Keys. The answer's shape: {entry.get('answer') or 'none'}")
        return _sign_in(name, root, key, entry)


def _end(root: Path, key: str, used: dict) -> None:
    def put(store: dict):
        entry = store.get(key)
        if not is_login(entry) or not same_use(used, entry) or (entry.get("session") or {}).get("at") != used["session"]["at"]:
            return False
        _drop_session(entry)
        for k in ("problem", "answer"):
            entry.pop(k, None)
        return True
    core._change_secrets(root, put)


def _logged(name: str, entry: dict):
    """A cloud login's requests go in the instance's egress log, those of a code too."""
    return _cloud()._public_only(name, "login") if entry["recipe"].get("mqtt") else contextlib.nullcontext()


def send_code(name: str, root: Path, key: str) -> None:
    """Ask the service to send the operator a one-time code. Only their own action calls this."""
    with _one_at_a_time(root, key):
        entry = _stored(root, key)
        rec = entry["recipe"]
        if not by_code(rec) or not (ask := rec["login"].get("code")):
            raise ValueError("this login has no code to ask for" if not by_code(rec) else
                             "the service sends no code for this login: it comes from an authenticator app")
        _paused(key, entry)
        if 0 <= time.time() - entry.get("code_at", 0) < MIN_AGE_S:
            raise TooSoon("a code was asked for less than a minute ago: wait for it, or ask again in a minute")

        def asked(store: dict):                  # before it is sent: an answer that never comes may still be a code sent
            if not is_login(now := store.get(key)) or not same_use(entry, now):
                return False
            now["code_at"] = time.time()
            return True
        core._change_secrets(root, asked)
        with _logged(name, entry):
            status, rh, raw = _exchange(name, key, entry, ask, {**_credentials(entry), "nonce": secrets.token_hex(8)}, TIMEOUT_S)
        kept, problem, form = _read(entry, ask, status, rh, raw)
        problem = f"no code was sent: {problem}" if problem else ""
        out: dict = {}

        def put(store: dict):
            now = store.get(key)
            if not is_login(now) or not same_use(entry, now):
                return False
            for k in ("problem", "answer", "retry_at"):
                now.pop(k, None)
            if problem:                          # a code sent before this one may still work
                _keep_masked(now, kept.values())
                now.update(problem=problem, answer=form, **_pause(status, rh))
            else:
                _drop_pending(now)
                now["pending"] = {"kept": kept, "at": time.time()}
            out.update(now)
            return True
        core._change_secrets(root, put)
        if not out:
            raise NotReady(f"login {key!r} was changed while the code was asked for: try again")
        if problem:
            raise NotReady(problem)


def enter_code(name: str, root: Path, key: str, code: str) -> dict:
    """Sign in with the operator's one-time code. It is used once and never stored."""
    code = _typed("code", code).strip()
    if not code:
        raise ValueError("The code is missing.")
    with _one_at_a_time(root, key):
        entry = _stored(root, key)
        if not by_code(entry["recipe"]):
            raise ValueError("this login takes no code")
        if _live(entry):
            return entry
        if entry["recipe"]["login"].get("code") and not entry.get("pending"):
            raise TooSoon("no code has been asked for: ask for one first")
        _paused(key, entry)
        with _logged(name, entry):
            return _sign_in(name, root, key, entry, code)


def stored(root: Path, key: str) -> dict | None:
    """The entry if it can be used as it is, without signing in."""
    entry = core.read_secrets(root).get(key)
    if not is_login(entry) or not sound(entry) or not entry.get("recipe"):
        return None
    return entry if not entry["recipe"]["login"] or _live(entry) else None


def same_use(before: dict, after: dict) -> bool:
    """Whether a login is still the one a running request started with: its recipe, hosts and the operator's values."""
    return all(before.get(k) == after.get(k) for k in ("recipe", "hosts", "filled"))


def _exchange(name: str, key: str, entry: dict, request: dict, values: dict[str, str], timeout: float) -> tuple[int, object, bytes]:
    """Send one request of a sign-in: (status, headers, body). Raises NotReady, with no value in it."""
    from . import broker
    rec = entry["recipe"]
    if not plain_http_allowed(name, request["url"]):
        raise NotReady(f"login {key!r} signs in over http: a password is sent only over https")
    headers = {"User-Agent": "SHAFT/1 (+https://github.com/dgrassi1984/shaft)", "Accept": "*/*"}
    own = _header_values(_render(request["headers"], values))
    headers = {k: v for k, v in headers.items() if k.lower() not in {h.lower() for h in own}} | own
    data, ctype = None, ""
    if "form" in request:
        data = urllib.parse.urlencode(_render(request["form"], values)).encode()
        ctype = "application/x-www-form-urlencoded"
    elif request is not rec["login"] and request["method"] != "GET" and "json" not in request:
        data = b""                               # all it says is in the address and the headers
    elif request["method"] != "GET":
        data, ctype = json.dumps(_render(request.get("json", {}), values)).encode(), "application/json"
    if ctype and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = ctype
    to = request["url"]
    if "query" in request:
        to += ("&" if urllib.parse.urlsplit(to).query else "?") + urllib.parse.urlencode(_render(request["query"], values))
    # a cloud device's login never leaves the public internet, whatever the instance was granted
    target = None if rec.get("mqtt") else _granted(name, request["url"])
    token = broker._granted.set(frozenset({target}) if target else frozenset())
    try:
        broker.check_public(request["url"])
        req = urllib.request.Request(to, data=data, headers=headers, method=request["method"])
        try:
            with broker._opener_no_redirects.open(req, timeout=timeout) as resp:
                return resp.status, resp.headers, resp.read(ANSWER_MAX)
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read(ANSWER_MAX)
    except Exception as e:                       # not an answer: nothing counted against the login
        quotes = isinstance(e, (http.client.BadStatusLine, http.client.UnknownProtocol)) \
            and not isinstance(e, http.client.RemoteDisconnected)   # what the service sent: never shown
        why = broker.NOT_HTTP if quotes else mask_text(_probe(entry, values), f"{type(e).__name__}: {e}")[:300]
        raise NoAnswer(f"could not sign in to {', '.join(rec['hosts'])}: {why}") from None
    finally:
        broker._granted.reset(token)


def _probe(entry: dict, values: dict[str, str]) -> dict:
    """The entry with what this sign-in alone holds, the one-time code too, to mask what is said about it."""
    more = [v for k, v in values.items() if k not in (*CREDENTIALS, *MADE) and len(v) >= TOKEN_MIN]
    if code := values.get("code"):               # a service may change its case, or read it as a number
        short = code.lstrip("0")
        more += {f(c) for c in (code, *([short] if len(short) >= PART_MIN else [])) for f in (str, str.upper, str.lower)}
    return {**entry, "seen": [*more, *entry.get("seen", [])]}


def _pause(status: int, rh) -> dict:
    """{"retry_at"} after HTTP 429."""
    if status != 429:
        return {}
    asked = str((rh.get("Retry-After") if rh else "") or "").strip()
    pause = min(int(asked), 86400) if re.fullmatch(r"[0-9]{1,9}", asked) else PAUSE_S
    return {"retry_at": time.time() + pause} if pause else {}


def _told(probe: dict, status: int, raw: bytes, missing: list[str]) -> tuple[str, str]:
    """(why an answer is no success, its shape), masked."""
    answer = _json(raw)
    clean = lambda t: mask_text(probe, t)
    said = "; ".join(_said(answer, clean))
    problem = clean(f"HTTP {status}" + (f", {said}" if said else "")
                    + (f"; no value at {', '.join(missing)}" if missing else ""))[:400]
    return problem, shape(answer, clean)[:1500] if answer is not None else f"not JSON, {len(raw)} bytes"


def _read(entry: dict, request: dict, status: int, rh, raw: bytes, values: dict[str, str] | None = None) -> tuple[dict, str, str]:
    """What a request around the sign-in gave: (its kept values, why it did not work or "", the answer's shape)."""
    answer = _json(raw)
    kept = {n: _token(where, rh, answer, 1) for n, where in request.get("keep", {}).items()}
    missing = [request["keep"][n] for n, v in kept.items() if not v] if status < 400 else []
    if status < 400 and not missing and ("ok" not in request or _matches(request["ok"], answer)):
        return kept, "", ""
    return kept, *_told(_probe(entry, {**(values or {}), **kept}), status, raw, missing)


def _sign_in(name: str, root: Path, key: str, entry: dict, code: str = "") -> dict:
    rec = entry["recipe"]
    login = rec["login"]
    values = {**_credentials(entry), "nonce": secrets.token_hex(8), "code": code, **(entry.get("pending") or {}).get("kept", {})}
    deadline = time.monotonic() + TIMEOUT_S
    left = lambda: max(1.0, deadline - time.monotonic())
    given: list[str] = []                        # what the preparing requests gave: masked from now on

    def ask(request: dict) -> tuple[int, object, bytes]:
        try:
            return _exchange(name, key, entry, request, values, left())
        except NotReady:                         # no outcome to record, but what was given stays masked
            if given:
                core._change_secrets(root, lambda store: is_login(now := store.get(key)) and _keep_masked(now, given) is None)
            raise
    for request in login.get("before", []):
        status, rh, raw = ask(request)
        kept, problem, form = _read(entry, request, status, rh, raw, values)
        given += kept.values()
        if problem:
            problem = f"{urllib.parse.urlsplit(request['url']).path}: {problem}"
            _fail(root, key, entry, status, rh, problem, form, given)
        values |= kept
    status, rh, raw = ask(login)
    answer = _json(raw)
    found = {n: _token(where, rh, answer, PART_MIN if rec.get("mqtt") else TOKEN_MIN) for n, where in rec["tokens"].items()}
    tokens = found if status < 400 else {}       # a refusal's are only masked
    typed = {v for v in secrets_of({**entry, "session": None, "pending": None, "seen": []})}
    if values["password"] and any(v in t for t in tokens.values() for v in typed):   # it would then go in every request
        tokens = {n: "" if any(v in t for v in typed) else t for n, t in tokens.items()}
    if code:                                     # nor is a code repeated in the answer a session; a short one may be in it by chance
        used = secrets_of(_probe({"recipe": rec, "hosts": rec["hosts"]}, {"code": code}))
        tokens = {n: "" if any(v == t or len(v) >= TOKEN_MIN and v in t for v in used) else t for n, t in tokens.items()}
    at_ = time.time()
    if tokens and all(tokens.values()):
        life = rec["lifetime"]
        life = at(answer, life) if isinstance(life, str) and not life.isdigit() else life
        try:
            life = float(life) if life is not None else 0.0
            # ended a little early, but never within MIN_AGE_S: "1 second" would sign in on every call
            until = at_ + max(life - min(60, life / 10), MIN_AGE_S) if life > 0 else None
        except (TypeError, ValueError):
            until = None
        new = {"tokens": tokens, "at": at_, **({"until": until} if until and math.isfinite(until) else {})}
        return _record(root, key, entry, session=new, given=given)
    probe = _probe(entry, values)
    probe["seen"] = [*[v for v in found.values() if v], *probe["seen"]]
    problem, form = _told(probe, status, raw, [rec["tokens"][n] for n, v in tokens.items() if not v])
    _fail(root, key, entry, status, rh, problem, form, given)


def _fail(root: Path, key: str, entry: dict, status: int, rh, problem: str, form: str, given: list[str]) -> None:
    _record(root, key, entry, problem=problem, answer=form, tried=time.time(), count=status != 429 and status < 500,
            retry_at=_pause(status, rh).get("retry_at", 0), given=given)
    raise NotReady(f"login {key!r} did not work: {problem}. The answer's shape: {form}")


def _record(root: Path, key: str, used: dict, *, session: dict | None = None, problem: str = "", answer: str = "",
            tried: float = 0, count: bool = False, retry_at: float = 0, given: list[str] = ()) -> dict:
    """Write a sign-in's outcome, unless it was changed, filled in again or deleted meanwhile (`used`: as it was).
    Returns the entry to use."""
    out: dict = {}

    def put(store: dict):
        entry = store.get(key)
        if not is_login(entry) or not same_use(used, entry):
            return False
        _drop_session(entry)
        _keep_masked(entry, given)
        for k in ("problem", "answer", "retry_at"):
            entry.pop(k, None)
        if session:
            entry["session"] = session
            _drop_pending(entry)
            for k in ("refused", "tried"):
                entry.pop(k, None)
        else:
            entry["problem"], entry["answer"], entry["tried"] = problem, answer, tried
            entry["refused"] = entry.get("refused", 0) + (1 if count else 0)
            if retry_at:
                entry["retry_at"] = retry_at
        out.update(entry)
        return True
    core._change_secrets(root, put)
    if session and not out:
        raise NotReady(f"login {key!r} was changed while the supervisor signed in: call again")
    return out


def attach(entry: dict, url: str, headers: dict[str, str], body, method: str) -> tuple[str, dict[str, str], object]:
    """The request with the login's `send` added: (url, headers, body)."""
    rec = entry["recipe"]
    values = entry["session"]["tokens"] if rec["login"] else _credentials(entry)
    send = _render(rec["send"], values)
    own = _header_values(send.get("headers", {}))
    dropped = {h.lower() for h in own} | {"accept-encoding", "range"}   # a packed or partial answer cannot be masked
    headers = {k: v for k, v in headers.items() if k.lower() not in dropped} | own
    if query := send.get("query"):
        parts = urllib.parse.urlsplit(url)
        kept = [p for p in parts.query.split("&") if p and urllib.parse.unquote_plus(p.split("=")[0]) not in query]
        url = urllib.parse.urlunsplit(parts._replace(query="&".join([*kept, urllib.parse.urlencode(query)])))
    if fields := send.get("body"):
        ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
        if method in ("GET", "HEAD"):
            raise ValueError("this login goes in the request's body: it cannot be used with GET or HEAD")
        if isinstance(body, str) and body and "x-www-form-urlencoded" in ctype:
            body = body + "&" + urllib.parse.urlencode(fields)
        elif body in (None, "") and "x-www-form-urlencoded" in ctype:
            body = urllib.parse.urlencode(fields)
        elif body in (None, "") or isinstance(body, dict):
            body = {**(body or {}), **fields}
        else:
            raise ValueError("this login goes in the request's body: give body as an object, or as form text with "
                             "Content-Type application/x-www-form-urlencoded")
    return url, headers, body

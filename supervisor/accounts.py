"""Passwords SHAFT makes and keeps for an instance's own accounts."""
from __future__ import annotations

import html.entities
import re
import secrets
import string
from datetime import datetime

from . import core

SYMBOLS = "-_.!@#%*+=?"
STATES = ("new", "used", "registered")


def is_account(entry):
    return isinstance(entry, dict) and entry.get("kind") == "account"


def _username(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 254 or not value.isprintable():
        raise ValueError("The user name must be one printable line of 1 to 254 characters.")
    return value


def _password(value):
    if not isinstance(value, str) or not 8 <= len(value) <= 1024 or not value.isprintable():
        raise ValueError("The password must be one printable line of 8 to 1024 characters.")
    return value


def shown(entry):
    hosts = entry.get("hosts")
    return {"hosts": [h for h in hosts if isinstance(h, str)] if isinstance(hosts, list) else [],
            "username": entry["username"] if isinstance(entry.get("username"), str) else "",
            "created": entry["created"] if isinstance(entry.get("created"), str) else None,
            "state": entry["state"] if entry.get("state") in STATES else "unknown"}


def describe(name, entry):
    row = shown(entry)
    return f"{name}: account · {', '.join(row['hosts'])} · {row['username']} · {row['state']}"


def make(root, name, host, username, length=20, symbols=True):
    if not isinstance(name, str) or not core.SECRET_NAME_RE.fullmatch(name):
        raise ValueError("Use a lowercase key name, such as example.")
    username = _username(username)
    if type(length) is not int or not 12 <= length <= 64 or type(symbols) is not bool:
        raise ValueError("Use a password length of 12 to 64 and a boolean for symbols.")
    groups = [string.ascii_uppercase, string.ascii_lowercase, string.digits] + ([SYMBOLS] if symbols else [])
    alphabet = "".join(groups)
    password = [secrets.choice(group) for group in groups]
    password.extend(secrets.choice(alphabet) for _ in range(length - len(groups)))
    secrets.SystemRandom().shuffle(password)
    entry = {"kind": "account", "hosts": [core._key_host(host)], "username": username, "password": "".join(password),
             "created": datetime.now().isoformat(timespec="seconds"), "state": "new"}

    def put(store):
        if name in store:
            raise core.KeyExists("A key with that name is already there.")
        store[name] = entry

    core._change_secrets(root, put)
    return shown(entry)


def _get(store, name):
    entry = store.get(name)
    if not is_account(entry):
        return None
    try:
        _username(entry.get("username"))
        _password(entry.get("password"))
        hosts = entry.get("hosts")
        if (not isinstance(hosts, list) or not hosts or any(core._key_host(h) != h for h in hosts)
                or entry.get("state") not in STATES):
            return None
    except ValueError:
        return None
    return entry


def get(root, name):
    return _get(core.read_secrets(root), name)


def same(before, after):
    return after is not None and all(before.get(k) == after.get(k) for k in ("created", "username", "password"))


def _update(root, name, update, expected=None):
    def put(store):
        entry = _get(store, name)
        if entry is None or expected is not None and not same(expected, entry):
            raise KeyError(name)
        return update(store, entry)
    return core._change_secrets(root, put)[name]


def mark_used(root, name, expected=None):
    def used(_store, entry):
        if entry["state"] != "new":
            return False
        entry["state"] = "used"
    _update(root, name, used, expected)


def mark_registered(root, name, expected=None):
    def registered(_store, entry):
        if entry["state"] == "registered":
            return False
        entry["state"] = "registered"
    _update(root, name, registered, expected)


def allow_host(root, name, host, expected=None):
    host = core._key_host(host)

    def allow(_store, entry):
        if host in entry["hosts"]:
            return False
        entry["hosts"].append(host)
    _update(root, name, allow, expected)


def change(root, name, username=None, password=None):
    from . import logins
    username = "" if username is None or username == "" else _username(username)
    password = "" if password is None or password == "" else _password(password)

    def edit(store, entry):
        entry.update(username=username or entry["username"], password=password or entry["password"], state="registered")
        for login in store.values():
            if logins.is_login(login) and logins.sound(login) and (login.get("recipe") or {}).get("account") == name:
                logins.account_changed(login, entry)

    return shown(_update(root, name, edit))


def passwords(root):
    return {entry["password"]: name for name, entry in core.read_secrets(root).items() if is_account(entry)
            and isinstance(entry.get("password"), str) and entry["password"]}


_ENTITIES: dict[str, list[str]] = {}
for _name, _sign in html.entities.html5.items():
    if _name.endswith(";"):
        _ENTITIES.setdefault(_sign, []).append(re.escape("&" + _name))


def _spelled(secret):
    """A pattern for a password whose characters are each escaped or not: a browser, a script and a server each leave other
    signs alone in an address, in JSON and in HTML (a form keeps `*`, encodeURIComponent keeps `!` as well)."""
    out = []
    for ch in secret:
        units = ch.encode("utf-16-be", "surrogatepass")
        coded = ["".join(rf"\\u{units[i:i + 2].hex()}" for i in range(0, len(units), 2)),
                 "".join(f"%(?:25)*{b:02x}" for b in ch.encode(errors="surrogatepass")),
                 rf"&#0*{ord(ch)};", rf"&#x0*{ord(ch):x};"]
        ways = [re.escape(ch), *_ENTITIES.get(ch, ())]
        if ch.isascii():
            coded.append(rf"\\x{ord(ch):02x}")
            if not ch.isalnum():
                ways.append(r"\\" + re.escape(ch))
        if ch == " ":
            ways.append(r"\+")
        # Only the hex of an escape is written in either case: the letter itself is another letter in the other one.
        out.append("(?:" + "|".join(ways) + "|(?i:" + "|".join(coded) + "))")
    return "".join(out)


def mask(value, passwords):
    """Mask a browser payload before formatting, truncating or writing it."""
    if not passwords:
        return value
    plain = sorted(passwords, key=len, reverse=True)
    pattern = re.compile("|".join(map(_spelled, plain)))

    def clean(item):
        if isinstance(item, str):
            for secret in plain:
                item = item.replace(secret, "(hidden)")
            # Every spelling starts an escape with one of these: most texts have none, and the pattern is slow.
            return pattern.sub("(hidden)", item) if any(sign in item for sign in "%&\\+") else item
        if isinstance(item, dict):
            return {k: clean(v) for k, v in item.items()}
        if isinstance(item, list):
            return [clean(v) for v in item]
        return item

    return clean(value)

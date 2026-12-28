"""Cloud devices: a login (supervisor/logins.py) whose recipe has an `mqtt` part, for a service that talks to its devices
over MQTT. Cloud only: nothing here ever connects to a device, asks for its address or looks for it on a network.

Three people's words, in three places:

- The instance writes the recipe with `secret_login`: the sign-in, the servers, the topics, the message and the named
  actions, each a `read` or a `command` (cloud_format).
- The operator reads it in the app (Settings › Keys) or the terminal, types the password, and picks the devices and
  whether commands are allowed. That is kept as the entry's `grant`, which no tool of the instance writes. A changed
  recipe waits for them again, devices and commands too.
- The supervisor signs in, keeps the session, the devices' keys and the connection, builds every message and gives back
  the answer's result only, with the login's values masked.

A call opens one connection, waits for one answer and closes it: between calls there is no connection, thread or timer.
Every destination, refused ones too, is a line in the instance's egress log."""
from __future__ import annotations

import contextlib
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import cloud_format as form
from . import core, logins, mqtt

CALL_S = 20              # one call, sign-in apart: connection, answer and a second try
STEPS_S = 20             # the requests after a sign-in, together: with it, under the app's wait for an answer
RENEW_S = 6 * 3600       # a refused session younger than this is not the reason: no new sign-in
COMMAND_WORDS = {"read": "cloud_read", "command": "cloud_command"}


class Unavailable(Exception):
    """The cloud did not answer. There is no other way to the device."""


def is_cloud(entry: dict | None) -> bool:
    return logins.is_login(entry) and logins.sound(entry) and any(
        (entry.get(k) or {}).get("mqtt") for k in ("recipe", "proposed"))


def live(entry: dict | None) -> dict | None:
    """The approved `mqtt` part of a login, or None."""
    return ((entry or {}).get("recipe") or {}).get("mqtt") if is_cloud(entry) else None


# -- the operator's grant ----------------------------------------------------------------------------------------------
def grant(entry: dict) -> dict:
    """{"devices": [ids], "commands": bool} as the operator left it. It holds only for the recipe it was given for, and
    anything damaged grants nothing."""
    g = entry.get("grant")
    if not isinstance(g, dict) or not live(entry) or g.get("digest") != logins.digest(entry["recipe"]):
        return {"devices": [], "commands": False}
    ids = g.get("devices")
    ids = [i for i in ids if form.device_id(i)] if isinstance(ids, list) else []
    return {"devices": ids, "commands": g.get("commands") is True}


def devices(entry: dict) -> list[dict]:
    """The devices last seen on the account, or the recipe's own: [{"id", "name"}]."""
    rows = (live(entry) or {}).get("devices") or entry.get("devices") or []
    return [{"id": d["id"], "name": d["name"]} for d in rows if isinstance(d, dict) and form.device_id(d.get("id"))
            and isinstance(d.get("name"), str)]


def set_grant(root: Path, key: str, ids: list[str], commands: bool, approved: str) -> None:
    """The operator's choice of devices and commands, for the recipe they were shown (`approved`, its digest)."""
    if not isinstance(ids, list) or not all(form.device_id(i) for i in ids) or type(commands) is not bool:
        raise ValueError("devices is a list of device ids, and commands is true or false")

    def put(store: dict) -> None:
        entry = store.get(key)
        if not live(entry):
            raise KeyError(key)
        if entry.get("proposed") or logins.digest(entry["recipe"]) != approved:
            raise logins.Changed("What this login asks for has just changed. Look at it again.")
        if unknown := set(ids) - {d["id"] for d in devices(entry)}:
            raise ValueError(f"no device {sorted(unknown)[0]} on this account")
        entry["grant"] = {"devices": sorted(set(ids)), "commands": commands, "digest": approved}
    core._change_secrets(root, put)


def shown(entry: dict) -> dict | None:
    """What the operator's apps show: the recipe that waits, or the one in use."""
    if not is_cloud(entry):
        return None
    rec = entry.get("proposed") or entry["recipe"]
    if not rec.get("mqtt"):
        return None
    g = grant(entry)
    return {"servers": rec["mqtt"]["servers"], "wire": form.wire(rec["mqtt"]),
            "actions": form.shown(rec["mqtt"]), "devices": [{**d, "allowed": d["id"] in g["devices"]} for d in devices(entry)],
            "commands": g["commands"]}


def offered(entry: dict) -> str:
    """What an instance may do with it, one line (secret_list, the tools' answers)."""
    m, g = live(entry), grant(entry)
    if not m:
        return ""
    if not g["devices"]:
        return "no device allowed yet: the operator picks them in your settings › Keys in the app"
    names = {d["id"]: d["name"] for d in devices(entry)}
    acts = {k: [n for n, a in m["actions"].items() if a["kind"] == k] for k in ("read", "command")}
    return ("devices " + ", ".join(f"{i} ({names.get(i, 'no longer on the account')})" for i in g["devices"])
            + f" · cloud_read: {', '.join(acts['read']) or 'none'} · cloud_command: "
            + ((", ".join(acts["command"]) or "none") if g["commands"] or not acts["command"] else "not allowed by the operator"))


def usable(root: Path) -> dict[str, bool]:
    """name -> whether commands are allowed, for each login with a device the operator picked."""
    out = {}
    for key, entry in core.read_secrets(root).items():
        if live(entry) and (g := grant(entry))["devices"]:
            out[key] = g["commands"]
    return out


# -- the session -------------------------------------------------------------------------------------------------------
def _recorder(name: str, via: str):
    """Writes a destination to the instance's egress log: where, the address, or why it was refused."""
    from .egress import Egress, log_path
    log = Egress(name, log_path(name))
    return lambda host, port, **fields: log._record(host, port, via=via, **fields)


@contextlib.contextmanager
def _public_only(name: str, via: str):
    """Every connection the broker's web opener makes inside is to a public address, tailnet grants or not, and logged."""
    from . import broker
    granted, seen = broker._granted.set(frozenset()), broker._connected.set(_recorder(name, via))
    try:
        yield
    finally:
        broker._connected.reset(seen)
        broker._granted.reset(granted)


def ready(name: str, root: Path, key: str, ended_at: float | None = None, look: bool = False) -> dict:
    """The entry with a session and the devices' keys. `look`: ask the service for its devices again."""
    entry = core.read_secrets(root).get(key)
    if live(entry) and any(r["url"].split(":")[0] != "https" for r in logins._requests(entry["recipe"]["login"])):
        raise logins.NotReady(f"login {key!r} is for a cloud service: it signs in only over https")
    with _public_only(name, "login"):
        entry = logins.session(name, root, key, ended_at)
    if not live(entry):
        raise logins.NotReady(f"login {key!r} has no approved cloud devices")
    if entry["session"].get("cloud") is not None and not look:
        return entry
    with logins._one_at_a_time(root, key):
        entry = core.read_secrets(root).get(key)
        if not live(entry) or not logins._live(entry):
            raise logins.NotReady(f"login {key!r} was changed while the supervisor signed in: call again")
        if entry["session"].get("cloud") is not None and not look:
            return entry
        slow = entry.get("steps_failed", 0) >= logins.TRIES
        if not look and time.time() - entry.get("steps_tried", 0) < (logins.SLOW_S if slow else logins.MIN_AGE_S):
            raise logins.NotReady(f"login {key!r} signed in, but its devices could not be read: {entry.get('problem', '')}. "
                                  f"The supervisor tries again in {'an hour' if slow else 'a minute'}, or as soon as the "
                                  "operator saves it again")
        return _steps(name, root, key, entry)


def _steps(name: str, root: Path, key: str, entry: dict) -> dict:
    """The requests after the sign-in: what they keep and the devices, stored with the session. Nothing of an answer is
    shown but its shape."""
    from . import broker
    m, values, found = live(entry), dict(entry["session"]["tokens"]), None
    kept: dict[str, str] = {}
    problem, deadline = "", time.monotonic() + STEPS_S
    for i, step in enumerate(m["steps"]):
        where = f"steps[{i}]"
        try:
            here = form.derived(step["derive"], {**values, **form.fresh()})
            url = form.words(f"{where}.url", step["url"], here)
            headers = {"User-Agent": "SHAFT/1 (+https://github.com/dgrassi1984/shaft)", "Accept": "*/*",
                       **{k: form.words(f"{where}.headers.{k}", v, here) for k, v in step["headers"].items()}}
            headers = {k: v for k, v in headers.items() if k.lower() != "accept-encoding"}
            _within(entry, url, step["url"])
            with _public_only(name, "https"):
                req = urllib.request.Request(url, headers=headers, method="GET")
                if (left := deadline - time.monotonic()) <= 0:
                    raise TimeoutError
                try:
                    with broker._opener_no_redirects.open(req, timeout=left) as resp:
                        status, rh, raw = resp.status, resp.headers, resp.read(logins.ANSWER_MAX)
                except urllib.error.HTTPError as e:
                    status, rh, raw = e.code, e.headers, e.read(logins.ANSWER_MAX)
        except form.Bad as e:
            problem = f"{where}: {e}"
            break
        except Exception as e:                   # no answer: the cloud is not available, nothing counted
            raise Unavailable(f"{where} got no answer ({type(e).__name__})") from None
        data = logins._json(raw)
        if status >= 400 or data is None:
            problem = f"{where}: HTTP {status}, " + _shape(entry, data, values, raw)
            break
        for n, path in step["keep"].items():
            if not (value := logins._token(path, rh, data, logins.PART_MIN)):
                problem = f"{where}: no value at {path}; " + _shape(entry, data, values, raw)
                break
            kept[n] = values[n] = value
        if problem:
            break
        if "devices" in step:
            found = _found(step["devices"], data, [*values.values()])
            if found is None:
                problem = f"{where}: no device at {', '.join(step['devices']['at'])}; " + _shape(entry, data, values, raw)
                break
    if found is None and not problem:
        found = [{**d, "keep": {}} for d in m.get("devices", [])]
    out: dict = {}

    def put(store: dict):
        now = store.get(key)
        if not live(now) or not logins.same_use(entry, now) or (now.get("session") or {}).get("at") != entry["session"]["at"]:
            return False
        if problem:
            now.update(problem=logins.mask_text({**now, "seen": [*kept.values(), *now.get("seen", [])]}, problem)[:900],
                       steps_failed=now.get("steps_failed", 0) + 1, steps_tried=time.time())
        else:
            for k in ("problem", "steps_failed", "steps_tried"):
                now.pop(k, None)
            old = (now["session"].get("cloud") or {})
            now["seen"] = list(dict.fromkeys([*now.get("seen", []), *logins.cloud_values({"session": {"cloud": old}})]))[-logins.SEEN_MAX:]
            now["session"]["cloud"] = {"kept": kept, "devices": found}
            now["devices"] = [{"id": d["id"], "name": d["name"]} for d in found]
        out.update(now)
        return True
    core._change_secrets(root, put)
    if not out:
        raise logins.NotReady(f"login {key!r} was changed while the supervisor signed in: call again")
    if problem:
        raise logins.NotReady(f"login {key!r} signed in, but {out['problem']}")
    return out


def _within(entry: dict, url: str, recipe_url: str) -> None:
    """A step goes only to the login's approved hosts, and a value never moves it elsewhere."""
    host, meant = (urllib.parse.urlsplit(u).netloc for u in (url, recipe_url))
    if host != meant or not core.key_allows(entry, urllib.parse.urlsplit(url).hostname or ""):
        raise form.Bad("its host is not among the login's hosts")


def _shape(entry: dict, data, values: dict, raw: bytes) -> str:
    probe = {**entry, "seen": [*[v for v in values.values() if isinstance(v, str)], *entry.get("seen", [])]}
    clean = lambda t: logins.mask_text(probe, t)
    if data is None:
        return f"the answer is not JSON, {len(raw)} bytes"
    said = "; ".join(logins._said(data, clean))
    return (f"it said {said}; " if said else "") + f"the answer's shape: {logins.shape(data, clean)[:600]}"


def _found(rule: dict, data, held: list[str]) -> list[dict] | None:
    """The devices of an answer: none is an answer too, and None means it has no list of them that can be read. Their ids and names are shown to the instance: a row where one holds a secret is left out."""
    out: dict[str, dict] = {}
    lists = [rows for path in rule["at"] if isinstance(rows := form.at(data, path), list)]
    for rows in lists:
        for row in rows:
            ident = form.at(row, rule["id"])
            ident = str(ident) if type(ident) is int else ident
            keep = {k: logins._token(p, None, row, logins.PART_MIN) for k, p in rule["keep"].items()}
            if not form.device_id(ident) or not all(keep.values()) or len(out) >= form.DEVICES_MAX:
                continue
            name = form.at(row, rule["name"])
            name = "".join(c for c in name if c.isprintable()).strip()[:80] if isinstance(name, str) else ""
            if any(v in ident or v in name for v in (*held, *keep.values())):
                continue
            out.setdefault(ident, {"id": ident, "name": name or ident, "keep": keep})
    return list(out.values()) if out or lists and not any(lists) else None


# -- a call ------------------------------------------------------------------------------------------------------------
def _allowed(name: str, root: Path, key: str, kind: str, action: str, device: str, args) -> tuple[dict, dict, dict]:
    """(entry, action, arguments) of a call the operator allowed. Everything is refused here, before any connection."""
    entry = core.read_secrets(root).get(key)
    if not is_cloud(entry):
        raise ValueError(f"you have no cloud login named {key!r} (secret_list shows yours)")
    m = live(entry)
    if not m:
        raise PermissionError(f"login {key!r} waits for the operator: your settings › Keys in the app")
    act = m["actions"].get(action) if isinstance(action, str) else None
    if not act:
        raise ValueError(f"login {key!r} has no action {str(action)[:40]!r}: {offered(entry)}")
    g = grant(entry)
    if act["kind"] != kind:
        raise PermissionError(f"{action} is a {act['kind']}: use {COMMAND_WORDS[act['kind']]}")
    if kind == "command" and not g["commands"]:
        raise PermissionError(f"the operator allows login {key!r} to read only: {action} is a command. They change it in your "
                              "settings › Keys in the app")
    if not g["devices"]:
        raise PermissionError(f"login {key!r}: {offered(entry)}")
    if device not in g["devices"]:
        raise PermissionError(f"device {str(device)[:60]!r} is not one the operator allowed: {offered(entry)}")
    return entry, act, form.arguments(act, args)


def _server(m: dict, values: dict) -> tuple[str, int]:
    """The server to use, always one of those approved."""
    if not m.get("server"):
        return form.server(m["servers"][0])
    host, port = form.server(form.words("mqtt.server", m["server"], values))
    if f"{host}:{port}" not in m["servers"]:
        raise PermissionError(f"the service names the server {host}:{port}, which is not among the approved ones "
                              f"({', '.join(m['servers'])}): nothing was sent")
    return host, port


def call(name: str, root: Path, key: str, kind: str, action: str, device: str = "", args=None) -> str:
    """One action on one device, as JSON: {"status": "ok", "result": …}, {"status": "error", "error": …} (the device's
    own), or {"status": "unavailable", "why": …}. A refusal raises."""
    entry = core.read_secrets(root).get(key)
    if not device and is_cloud(entry) and len(only := grant(entry)["devices"]) == 1:
        device = only[0]
    _allowed(name, root, key, kind, action, device, args)
    try:
        used = ready(name, root, key)
        # A server ends a connection when another comes with its client id: with a fixed one, calls take turns.
        turn = (lambda: logins._one_at_a_time(root, key + ":mqtt")) if live(used)["connect"].get("client_id") \
            else contextlib.nullcontext
        started = time.monotonic()
        try:
            with turn():
                started = time.monotonic()
                return _ask(name, root, key, kind, action, device, args, CALL_S)
        except mqtt.Refused as e:
            # The session may be over, or the service may be holding back too many connections: it says both the same way.
            # Signed in again only for an old session, so a busy server never costs the account a sign-in per call.
            session = used["session"]
            if e.code not in (4, 5) or time.time() - session["at"] < RENEW_S:
                raise
            # A new session that takes the operator's code is asked of them only when the server goes on refusing.
            if logins.by_code(used["recipe"]) \
                    and (core.read_secrets(root).get(key, {}).get("server_refused") or {}).get("n", 0) < logins.TRIES:
                raise
            left = max(1.0, CALL_S - (time.monotonic() - started))
        ready(name, root, key, session["at"])
        with turn():
            return _ask(name, root, key, kind, action, device, args, left)
    except (Unavailable, logins.NoAnswer) as e:
        return json.dumps({"status": "unavailable", "why": str(e)}, ensure_ascii=False)
    except mqtt.Refused as e:
        return json.dumps({"status": "unavailable", "why": f"the server refused: {e}"}, ensure_ascii=False)


def _masked(entry: dict, value):
    """A device's answer without the login's values, whole: each text, field name and number by itself."""
    pattern = logins._pattern(logins.secrets_of(entry))

    def clean(v):
        if isinstance(v, dict):
            return {clean(str(k)): clean(x) for k, x in v.items()}
        if isinstance(v, list):
            return [clean(x) for x in v]
        if v is None or isinstance(v, bool):
            return v
        text = v if isinstance(v, str) else json.dumps(v)
        said = pattern.sub(logins.MASKED.encode(), text.encode(errors="surrogateescape")).decode(errors="replace") if pattern else text
        return v if said == text else said
    return clean(value)


def _ask(name: str, root: Path, key: str, kind: str, action: str, device: str, args, call_s: float) -> str:
    # read again: signing in takes time, and the operator may have changed or withdrawn something meanwhile
    entry, act, given = _allowed(name, root, key, kind, action, device, args)
    m, session = live(entry), logins._live(entry)
    cloud = (session or {}).get("cloud")
    if not cloud:
        raise logins.NotReady(f"login {key!r} was changed while it was used: call again")
    row = next((d for d in cloud["devices"] if d["id"] == device), None)
    if row is None:
        raise ValueError(f"device {device!r} is no longer on the account")
    refused = entry.get("server_refused") or {}
    pause = logins.PAUSE_S if refused.get("n", 0) < logins.TRIES else logins.SLOW_S
    if refused.get("session") == session["at"] and (wait := refused["at"] + pause - time.time()) > 0:
        raise Unavailable(f"the server refused the last connection ({refused.get('why', '')}); SHAFT connects again in "
                          f"{int(wait // 60) + 1} min, so as not to lock the account")
    made = form.fresh()
    values = form.derived(m["derive"], {**session["tokens"], **cloud["kept"], **row["keep"], "device": device})
    host, port = _server(m, values)
    connect = {k: form.words(f"mqtt.connect.{k}", v, values) for k, v in m["connect"].items()}
    publish, listen = form.topics(m, values)
    payload = form.message(m, act, given, {**values, **made})
    hidden = {**entry, "seen": [*entry.get("seen", []), *(v for v in (*connect.values(), publish, listen,
                                                                  *form.made_values(m, {**values, **made})) if len(v) >= logins.PART_MIN)]}
    deadline, sent, why = time.monotonic() + call_s, False, ""
    record = _recorder(name, "mqtt")
    for _ in range(2):                           # a lost connection is made again once, checked from the start
        try:
            with mqtt.Session(mqtt.dial(host, port, deadline, record), deadline) as s:
                s.open(connect["username"], connect["password"], connect.get("client_id", ""))
                s.listen(listen)
                sent = True                      # from here it may have arrived, even if the write fails
                s.publish(publish, payload)
                while True:
                    ours, result, error = form.answer(m, s.receive(), values, {**made, "device": device})
                    if ours:
                        break
            if refused:
                _refused(root, key, entry, "")
            out = {"status": "error", "error": _masked(hidden, error)} if error is not None else \
                {"status": "ok", "result": _masked(hidden, result)}
            return json.dumps(out, ensure_ascii=False)
        except mqtt.Refused as e:
            _refused(root, key, entry, str(e))
            raise
        except mqtt.NotAllowed:                  # an address or a certificate that may not be used: not tried again
            raise
        except TimeoutError:
            why = "no answer in time" if sent else "the server did not answer in time"
            break
        except (mqtt.Lost, ssl.SSLError, OSError) as e:
            why = str(e) if isinstance(e, mqtt.Lost) else f"the connection failed ({type(e).__name__})"
            if sent and kind == "command":       # never sent twice
                break
    if sent and kind == "command":
        why += "; the command was sent and may have been carried out: read the device's state before you repeat it"
    raise Unavailable(why)


def _refused(root: Path, key: str, used: dict, why: str) -> None:
    """Remember that the server said no to this session, or (`why` empty) that it no longer does."""
    def put(store: dict):
        entry = store.get(key)
        if not live(entry) or not logins.same_use(used, entry) \
                or (entry.get("session") or {}).get("at") != used["session"]["at"]:   # another run signed in since
            return False
        last = entry.pop("server_refused", None) or {}
        n = last.get("n", 0) if last.get("session") == used["session"]["at"] else 0   # an earlier session's do not count
        if why:
            entry["server_refused"] = {"n": n + 1, "at": time.time(), "why": why, "session": used["session"]["at"]}
        return True
    core._change_secrets(root, put)

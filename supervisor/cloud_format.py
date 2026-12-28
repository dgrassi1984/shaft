"""What a cloud device login may do: its `mqtt` part, checked, shown to the operator, rendered and decoded. Pure: it
opens no connection and reads no store (supervisor/cloud.py does).

The instance writes this part, the operator approves the whole of it (logins.digest), and the supervisor alone builds
every message from it. So a device can be sent only the named actions the operator read, word for word, with values
inside the limits they read. It is a closed language: templates `{{name}}`, the operations of OPS, one cipher, one
frame. It has no code, no conditions and no address of a device."""
from __future__ import annotations

import base64
import binascii
import ctypes
import functools
import hashlib
import hmac
import json
import re
import secrets
import struct
import time
import unicodedata
import urllib.parse

ACTIONS_MAX, SERVERS_MAX, STEPS_MAX, DEVICES_MAX = 40, 8, 4, 50
MQTT_MAX = 16000                                 # characters of the whole part
NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")
_PLACE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_ONLY = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}\Z")
HEADERS_OURS = ("host", "content-length", "transfer-encoding", "connection", "accept-encoding", "proxy-authorization")
BUILT_IN = ("now", "now_ms", "id", "seq", "random", "nonce", "device")
NUMBERS = ("now", "now_ms", "id", "seq", "random")   # alone in a value, these stay numbers
DIGESTS = {"md5": hashlib.md5, "sha1": hashlib.sha1, "sha256": hashlib.sha256}
HMACS = {"hmac_md5": "md5", "hmac_sha1": "sha1", "hmac_sha256": "sha256"}
PLAIN_OPS = {"hex": lambda b: b.hex().encode(), "base64": base64.b64encode, "upper": bytes.upper, "lower": bytes.lower,
             "hex8": lambda b: b"%08x" % (int(b) & 0xFFFFFFFF), "unhex": binascii.unhexlify,
             **{k: (lambda b, f=f: f(b).digest()) for k, f in DIGESTS.items()}}
WIDTHS = {"u8": ">B", "u16": ">H", "u32": ">I"}
CIPHERS = {"aes-128-ecb": 16, "aes-128-cbc": 16, "aes-256-ecb": 32, "aes-256-cbc": 32}
_DEVICE_ID = re.compile(r"[A-Za-z0-9_.:@=-]{1,128}")   # one topic segment: never /, + or #
_ASKS = re.compile(r"(?:get|read|query|list|status|state|info|report|fetch)(?![a-z])", re.I)
_BLANK = set("\u115f\u1160\u3164\uffa0\u2800\u034f")   # printable, and seen as nothing


class Bad(ValueError):
    """The part is not one the supervisor can use; the message says what to correct."""


# -- checking ----------------------------------------------------------------------------------------------------------
def _object(what: str, given, takes: set[str], needs: set[str] = frozenset()) -> dict:
    if not isinstance(given, dict):
        raise Bad(f"{what} must be an object")
    if extra := sorted(map(str, set(given) - takes)):
        raise Bad(f"{what} does not take {', '.join(extra)}; it takes {', '.join(sorted(takes))}")
    if missing := sorted(needs - set(given)):
        raise Bad(f"{what} needs {', '.join(missing)}")
    return given


def _names(what: str, value, known: set[str]) -> set[str]:
    """The names a text, object or list uses, each of them known."""
    if isinstance(value, dict):
        for k in value:
            if "{{" in str(k):
                raise Bad(f"{what}: a placeholder goes in a value, not in a field's name")
        return {n for v in value.values() for n in _names(what, v, known)}
    if isinstance(value, list):
        return {n for v in value for n in _names(what, v, known)}
    if not isinstance(value, str):
        return set()
    if "{{" in _PLACE.sub("", value):
        raise Bad(f"{what}: a placeholder is written {{{{name}}}}")
    used = set(_PLACE.findall(value))
    if bad := sorted(used - known):
        raise Bad(f"{what} uses {{{{{bad[0]}}}}}, which is not known there: {', '.join(sorted(known))}")
    return used


def _visible(value, depth: int = 0) -> None:
    """The operator reads what is approved: every text in it, names of fields too, has only characters that show."""
    if depth > 20:
        raise Bad("mqtt is nested too deeply")
    if isinstance(value, (dict, list)):
        for v in [*value, *value.values()] if isinstance(value, dict) else value:
            _visible(v, depth + 1)
    elif isinstance(value, str) and not (value.isprintable() and not _BLANK & set(value) and all(
            c.isascii() or unicodedata.category(c) not in ("Mn", "Me", "Cf") for c in value)):
        raise Bad(f"{ascii(value)[:80]} has a character that does not show")


def _string(what: str, value, most: int = 1000) -> str:
    if not isinstance(value, str) or not value or len(value) > most or not value.isprintable():
        raise Bad(f"{what} must be one line of text, at most {most} characters")
    return value


def _derive(what: str, given, known: set[str]) -> tuple[list[dict], set[str]]:
    """Checked derived values, and the names known after them. Each is a text and the operations done to it in turn."""
    known = set(known)
    if given in (None, []):
        return [], known
    if not isinstance(given, list) or len(given) > 12:
        raise Bad(f"{what} is a list of at most 12 {{name, text, do}}")
    out = []
    for row in given:
        row = _object(what, row, {"name", "text", "do"}, {"name", "text"})
        name = row["name"]
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in known | set(BUILT_IN):
            raise Bad(f"{what}: {name!r} is not a new name (lowercase letters, digits, _)")
        _names(f"{what}.{name}", _string(f"{what}.{name}.text", row["text"]), known)
        do = row.get("do") or []
        if not isinstance(do, list) or len(do) > 6:
            raise Bad(f"{what}.{name}.do is a list of at most 6 operations")
        for op in do:
            if isinstance(op, str) and op in PLAIN_OPS:
                continue
            if isinstance(op, dict) and len(op) == 1:
                (how, arg), = op.items()
                if how in HMACS:
                    _names(f"{what}.{name}.{how}", _string(f"{what}.{name}.{how}", arg), known)
                    continue
                if how in ("cut", "pick") and isinstance(arg, list) and 0 < len(arg) <= 128 \
                        and all(type(i) is int and 0 <= i < 4096 for i in arg) and (how == "pick" or len(arg) == 2):
                    continue
            raise Bad(f"{what}.{name}: unknown operation {json.dumps(op)[:80]}; use {', '.join(PLAIN_OPS)}, "
                      + ", ".join(f'{{"{h}": key}}' for h in HMACS) + ', {"cut": [from, to]}, {"pick": [positions]}')
        out.append({"name": name, "text": row["text"], "do": do})
        known.add(name)
    return out, known


def _hashed(derive: list[dict], unknown: set[str]) -> set[str]:
    """The derived values nothing readable can be hidden in: a digest of something the recipe's writer cannot know
    (`unknown`). A digest of words of theirs could be searched until a piece of it says something."""
    out: set[str] = set()
    for r in derive:
        used = set(_PLACE.findall(r["text"]))
        digest = False
        for op in r["do"]:
            digest |= op in DIGESTS if isinstance(op, str) else bool(set(op) & set(HMACS))
            if isinstance(op, dict) and set(op) & set(HMACS):
                used |= set(_PLACE.findall(next(iter(op.values()))))
        if digest and used & (unknown | out):
            out.add(r["name"])
    return out


def server(value) -> tuple[str, int]:
    """(host, port) of an MQTT server written `host:port`, or as an address with a TLS scheme."""
    text = value.strip() if isinstance(value, str) else ""
    if "://" not in text:
        text = "mqtts://" + text
    try:
        parts = urllib.parse.urlsplit(text)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        raise Bad("an MQTT server is written host:port") from None
    if parts.scheme not in ("mqtts", "ssl", "tls") or not port or "@" in parts.netloc or parts.path not in ("", "/") \
            or parts.query or parts.fragment:
        raise Bad("an MQTT server is written host:port, over TLS only")
    if not re.fullmatch(r"(?=.{4,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", host):
        raise Bad("an MQTT server is a full host name, never a number or a local name")
    if local_name(host):
        raise Bad(f"{host} is a local name: only the service's public servers are used")
    return host, port


# Names that exist only on a local or private network. Even looking one up may ask the local network (.local does).
LOCAL_NAMES = ("local", "localhost", "localdomain", "lan", "home", "internal", "intranet", "private", "corp", "home.arpa",
               "ts.net")


def local_name(host: str) -> bool:
    host = host.lower().rstrip(".")
    return "." not in host or any(host == n or host.endswith("." + n) for n in LOCAL_NAMES)


def _topic(what: str, value, known: set[str]) -> str:
    value = _string(what, value, 500)
    _names(what, value, known)
    if "+" in value or "#" in value:
        raise Bad(f"{what} is one exact topic: + and # are not allowed")
    if not any(_ONLY.match(part) and "device" in _PLACE.findall(part) for part in value.split("/")):
        raise Bad(f"{what} must have {{{{device}}}} as one of its parts, so that it names the authorised device")
    return value


def _cipher(what: str, given, known: set[str]) -> dict | None:
    if given is None:
        return None
    given = _object(what, given, {"name", "key", "iv"}, {"name", "key"})
    if given["name"] not in CIPHERS:
        raise Bad(f"{what}.name is one of {', '.join(CIPHERS)}")
    if given["name"].endswith("cbc") != ("iv" in given):
        raise Bad(f"{what}: iv goes with a cbc cipher, and only with one")
    for k in ("key", "iv"):
        if k in given and not (isinstance(given[k], str) and _ONLY.match(given[k])):
            raise Bad(f"{what}.{k} is one placeholder, e.g. {{{{key}}}}")
    _names(what, given, known)
    return dict(given)


def _frame(what: str, given, known: set[str], reading: bool) -> list[dict] | None:
    """The bytes around the body. Writing: text, numbers, the body's size, the body, a crc32. Reading: the same, with
    `skip`, where a number is given a name."""
    if given is None:
        return None
    if not isinstance(given, list) or not 0 < len(given) <= 16:
        raise Bad(f"{what} is a list of at most 16 parts")
    out, bodies = [], 0
    for i, part in enumerate(given):
        if not isinstance(part, dict) or len(part) != 1:
            raise Bad(f"{what}: each part is an object with one field")
        (kind, value), = part.items()
        if kind == "body" and value is True:
            bodies += 1
        elif kind in ("size", "crc32") and value in WIDTHS and (kind == "size" or value == "u32"):
            if kind == "size" and (bodies or any("size" in p for p in out)):
                raise Bad(f"{what}: size comes once, before the body")
        elif kind == "skip" and reading and type(value) is int and 0 < value <= 4096:
            pass
        elif kind == "text" and not reading and isinstance(value, str) and 0 < len(value) <= 8 and value.isascii():
            pass                                 # short: a version, never words that say what to do
        elif kind in WIDTHS and reading and isinstance(value, str) and NAME.fullmatch(value) \
                and value not in known | set(BUILT_IN):
            known.add(value)
        elif kind in WIDTHS and not reading and (type(value) is int and 0 <= value < 256 ** struct.calcsize(WIDTHS[kind])
                                                 or isinstance(value, str) and _ONLY.match(value)
                                                 and _PLACE.findall(value)[0] in NUMBERS):
            pass
        else:
            raise Bad(f"{what}: part {i + 1} is not one it takes")
        out.append({kind: value})
    if bodies != 1:
        raise Bad(f"{what} needs {{\"body\": true}} once")
    return out


def _params(what: str, given) -> dict:
    """An action's arguments: a number within limits, or one of a list. Nothing free: the operator reads every value
    that can be sent."""
    out = {}
    for name, rule in _object(what, given or {}, set(given or {})).items():
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in BUILT_IN:
            raise Bad(f"{what}: {name!r} is not a name you can use")
        rule = _object(f"{what}.{name}", rule, {"min", "max", "one_of", "list"})
        if set(rule) - {"list"} == {"min", "max"} and type(rule["min"]) is int and type(rule["max"]) is int \
                and -2 ** 53 <= rule["min"] <= rule["max"] <= 2 ** 53:
            pass
        elif set(rule) - {"list"} == {"one_of"} and isinstance(rule["one_of"], list) and 0 < len(rule["one_of"]) <= 40 \
                and all(type(v) in (int, str) and len(str(v)) <= 60 and "{{" not in str(v) for v in rule["one_of"]):
            pass
        else:
            raise Bad(f'{what}.{name} is {{"min": 1, "max": 9}} or {{"one_of": [...]}}, with "list": n for up to n of them')
        if "list" in rule and (type(rule["list"]) is not int or not 0 < rule["list"] <= 50):
            raise Bad(f"{what}.{name}.list is how many at most, up to 50")
        out[name] = dict(rule)
    return out


def _has(value, key: str) -> list:
    """Every value of a one-field object `{key: …}` inside a message."""
    if isinstance(value, dict):
        if set(value) == {key}:
            return [value[key]]
        return [x for v in value.values() for x in _has(v, key)]
    return [x for v in value for x in _has(v, key)] if isinstance(value, list) else []


def check(given, tokens: set[str]) -> dict:
    """The checked `mqtt` part of a login whose sign-in gives `tokens`, or Bad saying what to correct."""
    given = _object("mqtt", given, {"steps", "devices", "derive", "servers", "server", "connect", "publish", "subscribe",
                                    "message", "answer", "actions"},
                    {"servers", "connect", "publish", "subscribe", "message", "answer", "actions"})
    _visible(given)
    if len(json.dumps(given)) > MQTT_MAX:
        raise Bad(f"mqtt is over {MQTT_MAX} characters")
    if bad := sorted(tokens & set(BUILT_IN)):
        raise Bad(f"tokens: {bad[0]} is a name the supervisor uses; choose another")
    plain = {"now", "now_ms", "nonce", "random"}
    known, steps, found = set(tokens), [], False
    rows = given.get("steps") or []
    if not isinstance(rows, list) or len(rows) > STEPS_MAX:
        raise Bad(f"mqtt.steps is a list of at most {STEPS_MAX} requests")
    kept: set[str] = set()
    for i, row in enumerate(rows):
        what = f"mqtt.steps[{i}]"
        row = _object(what, row, {"url", "headers", "derive", "keep", "devices"}, {"url"})
        derive, here = _derive(what + ".derive", row.get("derive"), known | plain)
        url = _string(what + ".url", row["url"])
        _names(what + ".url", url, here)
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or "{{" in parts.netloc or not parts.hostname or "@" in parts.netloc \
                or not re.fullmatch(r"[!-~]+", url):
            raise Bad(f"{what}.url is a plain https address: its host has no placeholder")
        headers = _object(what + ".headers", row.get("headers") or {}, set(row.get("headers") or {}))
        for k, v in headers.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]+", k) or k.lower() in HEADERS_OURS:
                raise Bad(f"{what}.headers: {k!r} is not a header you can set")
            _names(what + ".headers", _string(f"{what}.headers.{k}", v), here)
        keep = _object(what + ".keep", row.get("keep") or {}, set(row.get("keep") or {}))
        out = {"url": url, "headers": dict(headers), "derive": derive, "keep": {}}
        for k, where in keep.items():
            if not NAME.fullmatch(str(k)) or k in known | set(BUILT_IN):
                raise Bad(f"{what}.keep: {k!r} is not a new name")
            out["keep"][k] = _string(f"{what}.keep.{k}", where, 200)
            known.add(k)
        if row.get("devices") is not None:
            if found:
                raise Bad("only one step gives the devices")
            found = True
            dev = _object(what + ".devices", row["devices"], {"at", "id", "name", "keep"}, {"at", "id"})
            more = _object(what + ".devices.keep", dev.get("keep") or {}, set(dev.get("keep") or {}))
            for k in more:
                if not NAME.fullmatch(str(k)) or k in known | set(BUILT_IN):
                    raise Bad(f"{what}.devices.keep: {k!r} is not a new name")
            out["devices"] = {"at": [_string(what + ".devices.at", a, 200) for a in
                                     (dev["at"] if isinstance(dev["at"], list) else [dev["at"]])][:4],
                              "id": _string(what + ".devices.id", dev["id"], 200),
                              "name": _string(what + ".devices.name", dev.get("name") or dev["id"], 200),
                              "keep": {k: _string(f"{what}.devices.keep.{k}", v, 200) for k, v in more.items()}}
            kept = set(more)
        steps.append(out)
    listed = given.get("devices")
    if bool(listed) == found:
        raise Bad("the devices come from one step (steps[n].devices) or from mqtt.devices, a list of {id, name}: "
                  "give one of the two")
    out: dict = {"steps": steps}
    if listed:
        if not isinstance(listed, list) or len(listed) > DEVICES_MAX:
            raise Bad(f"mqtt.devices is a list of at most {DEVICES_MAX} {{id, name}}")
        out["devices"] = []
        for d in listed:
            d = _object("mqtt.devices", d, {"id", "name"}, {"id"})
            if not device_id(d["id"]):
                raise Bad("mqtt.devices: an id has letters, digits and _.:@=- only")
            out["devices"].append({"id": d["id"], "name": _string("mqtt.devices.name", d.get("name") or d["id"], 80)})
    if known & kept or kept & set(BUILT_IN):
        raise Bad("a name is given twice")
    known |= kept
    out["derive"], known = _derive("mqtt.derive", given.get("derive"), known | {"device"})
    servers = given["servers"] if isinstance(given["servers"], list) else [given["servers"]]
    if not 0 < len(servers) <= SERVERS_MAX:
        raise Bad(f"mqtt.servers lists 1 to {SERVERS_MAX} servers, each host:port")
    out["servers"] = ["%s:%d" % s for s in dict.fromkeys(server(s) for s in servers)]
    if given.get("server") is not None:
        out["server"] = _string("mqtt.server", given["server"], 300)
        _names("mqtt.server", out["server"], known)
    elif len(out["servers"]) > 1:
        raise Bad("with several servers, mqtt.server says which one: the placeholder of the address the service gives")
    connect = _object("mqtt.connect", given["connect"], {"username", "password", "client_id"}, {"username", "password"})
    out["connect"] = {k: _string(f"mqtt.connect.{k}", v) for k, v in connect.items()}
    _names("mqtt.connect", out["connect"], known)
    out["publish"] = _topic("mqtt.publish", given["publish"], known)
    out["subscribe"] = _topic("mqtt.subscribe", given["subscribe"], known)

    message = _object("mqtt.message", given["message"], {"derive", "json", "cipher", "frame"}, {"json"})
    derive, here = _derive("mqtt.message.derive", message.get("derive"), known | set(BUILT_IN))
    if not isinstance(message["json"], dict):
        raise Bad("mqtt.message.json must be an object")
    # What a derived text says would not be seen by the operator, so in a message it must be a digest of the session's.
    unknown = (known - {r["name"] for r in out["derive"]} - {"device"}) | set(BUILT_IN) - {"device"}
    seen = unknown | {"device"} | _hashed(out["derive"] + derive, unknown)
    _names("mqtt.message.json (a derived value needs a digest there)", message["json"], seen)
    fields = _has(message["json"], "$value")
    if not fields or not all(isinstance(f, str) and NAME.fullmatch(f) for f in fields):
        raise Bad('mqtt.message.json says where an action goes with {"$value": "method"}, once for each of its fields')
    out["message"] = {"derive": derive, "json": message["json"],
                      "cipher": _cipher("mqtt.message.cipher", message.get("cipher"), here),
                      "frame": _frame("mqtt.message.frame", message.get("frame"), set(), False)}

    answer = _object("mqtt.answer", given["answer"], {"derive", "cipher", "frame", "match", "result", "error"}, {"match", "result"})
    named = known | {"device"}
    frame = _frame("mqtt.answer.frame", answer.get("frame"), named, True)
    derive, here = _derive("mqtt.answer.derive", answer.get("derive"), named)
    match = _object("mqtt.answer.match", answer["match"], set(answer["match"]) if isinstance(answer["match"], dict) else set())
    if "{{id}}" not in [v.replace(" ", "") for v in match.values() if isinstance(v, str)]:
        raise Bad('mqtt.answer.match says which answer is ours, by the number that was sent: {"path.to.id": "{{id}}"}')
    if "{{id}}" not in json.dumps(message["json"]).replace(" ", ""):
        raise Bad("mqtt.message.json must send {{id}}, so that its answer can be told apart")
    _names("mqtt.answer.match", match, {"id", "seq", "random", "device"})
    out["answer"] = {"frame": frame, "derive": derive, "cipher": _cipher("mqtt.answer.cipher", answer.get("cipher"), here),
                     "match": {_string("mqtt.answer.match", k, 200): v for k, v in match.items()},
                     "result": _string("mqtt.answer.result", answer["result"], 200),
                     "error": _string("mqtt.answer.error", answer["error"], 200) if answer.get("error") else None}

    actions = _object("mqtt.actions", given["actions"], set(given["actions"]) if isinstance(given["actions"], dict) else set())
    if not 0 < len(actions) <= ACTIONS_MAX:
        raise Bad(f"mqtt.actions names 1 to {ACTIONS_MAX} actions")
    out["actions"] = {}
    for name, a in actions.items():
        what = f"mqtt.actions.{name}"
        if not NAME.fullmatch(str(name)):
            raise Bad(f"{what}: a name has lowercase letters, digits and _")
        a = _object(what, a, {"kind", "about", "send", "args"}, {"kind", "send"})
        if a["kind"] not in ("read", "command"):
            raise Bad(f"{what}.kind is read (it changes nothing) or command")
        send = _object(what + ".send", a["send"], set(fields), set(fields))
        args = _params(what + ".args", a.get("args"))
        used = _names(what + ".send", send, set(args))
        if unused := sorted(set(args) - used):
            raise Bad(f"{what}: {unused[0]} is never used")
        for text in _texts(send):
            if "{{" in text and not _ONLY.match(text):
                raise Bad(f"{what}.send: an argument stands alone in its value")
        if _has(send, "$value") or _has(send, "$json"):
            raise Bad(f"{what}.send takes plain values")
        out["actions"][name] = {"kind": a["kind"], "about": _string(what + ".about", a.get("about") or name, 200),
                                "send": send, "args": args}
    return out


def _texts(value) -> list[str]:
    if isinstance(value, dict):
        return [t for v in value.values() for t in _texts(v)]
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    return [value] if isinstance(value, str) else []


def device_id(value) -> bool:
    return isinstance(value, str) and value != "none" and bool(_DEVICE_ID.fullmatch(value))   # --allow none is no device


# -- what the operator reads -------------------------------------------------------------------------------------------
def _limits(rule: dict) -> str:
    one = f"{rule['min']} to {rule['max']}" if "min" in rule else "one of " + ", ".join(json.dumps(v, ensure_ascii=False) for v in rule["one_of"])
    return f"up to {rule['list']} of: {one}" if "list" in rule else one


def _marked(text: str, args: dict | None = None) -> str:
    """A text as it will be sent, with ‹…› for what is filled in then."""
    return _PLACE.sub(lambda m: f"‹{m[1]}: {_limits(args[m[1]])}›" if m[1] in (args or {}) else f"‹{m[1]}›", text)


def _seen(value, send: dict, args: dict) -> str:
    """A message as it will be sent: what goes as a number or a list is not in quotes, as in the message itself, and an
    object sent as text is written ‹text›{…}."""
    if isinstance(value, dict):
        if set(value) == {"$value"} and send:
            return _seen(send[value["$value"]], {}, args)
        if set(value) == {"$json"}:
            return "‹text›" + _seen(value["$json"], send, args)
        return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {_seen(v, send, args)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_seen(v, send, args) for v in value) + "]"
    if isinstance(value, str) and (only := _ONLY.match(value)) and (
            only[1] in NUMBERS or only[1] in args):
        return _marked(value, args)
    return json.dumps(_marked(value, args) if isinstance(value, str) else value, ensure_ascii=False)


def shown(mqtt: dict) -> list[dict]:
    """Every action, reads first: its kind and the very message it sends. `unsure`: it is called a read, and some word it
    sends does not start by asking (get, read, status…)."""
    rows = []
    for name, a in sorted(mqtt["actions"].items(), key=lambda kv: (kv[1]["kind"] != "read", kv[0])):
        said = _texts(a["send"])
        rows.append({"name": name, "kind": a["kind"], "about": a["about"],
                     "sends": _seen(mqtt["message"]["json"], a["send"], a["args"]),
                     "unsure": a["kind"] == "read" and not (said and all(_ASKS.match(t) for t in said))})
    return rows


def wire(mqtt: dict) -> list[str]:
    """Everything else that is sent, or decides what is, one line each: the operator approves these too."""
    def made(rows: list[dict]) -> list[str]:
        return [f"‹{r['name']}› is " + ", ".join([_marked(r["text"]), *(o if isinstance(o, str) else " ".join(
            _marked(x) if isinstance(x, str) else json.dumps(x) for kv in o.items() for x in kv) for o in r["do"])]) for r in rows]
    out = []
    for step in mqtt["steps"]:
        out += [f"GET {_marked(step['url'])}", *(f"with {k}: {_marked(v)}" for k, v in step["headers"].items()), *made(step["derive"])]
        out += [f"keeps ‹{k}› from {v}" for k, v in step["keep"].items()]
        if dev := step.get("devices"):
            out.append(f"devices at {', '.join(dev['at'])}: id {dev['id']}, name {dev['name']}"
                       + "".join(f", ‹{k}› from {v}" for k, v in dev["keep"].items()))
    out += made(mqtt["derive"])
    if mqtt.get("server"):
        out.append(f"server {_marked(mqtt['server'])}, only if it is one of those approved")
    out += [f"connects with {k} {_marked(v)}" for k, v in mqtt["connect"].items()]
    out += [f"publishes to {_marked(mqtt['publish'])}", f"listens to {_marked(mqtt['subscribe'])}"]
    m = mqtt["message"]
    out += made(m["derive"])
    if c := m["cipher"]:
        out.append(f"encrypts with {c['name']}, key {_marked(c['key'])}" + (f", iv {_marked(c['iv'])}" if "iv" in c else ""))
    if m["frame"]:
        out.append("message bytes: " + " ".join("‹message›" if k == "body" else f"‹{k}›:{v}" if k in ("size", "crc32")
                                                 else json.dumps(v) if k == "text" else f"{_marked(str(v))}:{k}" for p in m["frame"] for k, v in p.items()))
    a = mqtt["answer"]
    return [*out, f"gives back {a['result']}" + (f", or the error at {a['error']}" if a["error"] else "")]


def made_values(mqtt: dict, values: dict) -> list[str]:
    """What the message and the connection derive from the session, as texts, to be masked in the answer."""
    held = derived(mqtt["message"]["derive"], values)
    rows = [held[r["name"]] for r in (*mqtt["derive"], *mqtt["message"]["derive"])]
    return [t for v in rows for t in ([v.decode()] if v.isascii() else [v.hex(), base64.b64encode(v).decode()])]


# -- values ------------------------------------------------------------------------------------------------------------
def fresh() -> dict:
    """The values made anew for each request."""
    now = time.time()
    return {"now": int(now), "now_ms": int(now * 1000), "id": 10000 + secrets.randbelow(22767),
            "seq": 100000 + secrets.randbelow(899999), "random": 10000 + secrets.randbelow(89999),
            "nonce": secrets.token_urlsafe(6)}


def _bytes(value) -> bytes:
    return value if isinstance(value, bytes) else str(value).encode()


def fill(text: str, values: dict) -> bytes:
    return re.sub(rb"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}", lambda m: _bytes(values[m[1].decode()]), text.encode())


def words(what: str, text: str, values: dict) -> str:
    try:
        out = fill(text, values).decode()
    except UnicodeDecodeError:
        raise Bad(f"{what} is made of raw bytes: end its derived value with hex or base64") from None
    if not out.isprintable():
        raise Bad(f"{what} would hold a character that is not printable")
    return out


def derived(rows: list[dict], values: dict) -> dict:
    out = dict(values)
    for row in rows:
        raw = fill(row["text"], out)
        for op in row["do"]:
            try:
                if isinstance(op, str):
                    raw = PLAIN_OPS[op](raw)
                    continue
                (how, arg), = op.items()
                raw = raw[arg[0]:arg[1]] if how == "cut" else bytes(raw[i] for i in arg) if how == "pick" \
                    else hmac.new(fill(arg, out), raw, HMACS[how]).digest()
            except (ValueError, IndexError):     # its text is a value: not quoted
                raise Bad(f"{row['name']}: {json.dumps(op)[:60]} cannot be done to its value") from None
        out[row["name"]] = raw
    return out


def _built(value, send: dict, values: dict):
    if isinstance(value, dict):
        if set(value) == {"$value"} and send:
            return _built(send[value["$value"]], {}, values)
        if set(value) == {"$json"}:
            return json.dumps(_built(value["$json"], send, values), separators=(",", ":"), ensure_ascii=False)
        return {k: _built(v, send, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_built(v, send, values) for v in value]
    if not isinstance(value, str):
        return value
    if (only := _ONLY.match(value)) and isinstance(values[only[1]], (int, list)):
        return values[only[1]]
    return words("the message", value, values)


def arguments(action: dict, given) -> dict:
    """An action's arguments, each inside what the operator read."""
    given = {} if given in (None, "") else given
    rules = action["args"]
    if not isinstance(given, dict) or set(given) != set(rules):
        raise ValueError("args must be " + ("empty" if not rules else "an object with " + ", ".join(
            f"{k} ({_limits(r)})" for k, r in rules.items())))
    for name, value in given.items():
        rule = rules[name]
        many = "list" in rule
        items = value if many and isinstance(value, list) and 0 < len(value) <= rule["list"] else [] if many else [value]
        fits = (lambda v: type(v) is int and rule["min"] <= v <= rule["max"]) if "min" in rule else \
            (lambda v: any(type(v) is type(w) and v == w for w in rule["one_of"]))
        if not items or not all(fits(v) for v in items):
            raise ValueError(f"args.{name} must be {_limits(rule)}")
    return dict(given)


# -- messages ----------------------------------------------------------------------------------------------------------
@functools.cache
def _crypt():
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    f = lib.CCCrypt
    f.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
                  ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    f.restype = ctypes.c_int32
    return f


def aes(name: str, key: bytes, iv: bytes | None, data: bytes, encrypt: bool) -> bytes:
    """AES with PKCS#7 padding, by macOS (CommonCrypto): Python's own library has no cipher."""
    if len(key) != CIPHERS[name] or (iv is not None and len(iv) != 16):
        raise Bad(f"{name} takes a key of {CIPHERS[name]} bytes" + (" and an iv of 16" if iv is not None else ""))
    if not encrypt and (not data or len(data) % 16):
        raise Bad("not a whole encrypted message")
    room, moved = len(data) + 16, ctypes.c_size_t()
    out = ctypes.create_string_buffer(room)
    options = 1 | (2 if iv is None else 0)       # kCCOptionPKCS7Padding, kCCOptionECBMode
    if _crypt()(0 if encrypt else 1, 0, options, key, len(key), iv, data, len(data), out, room, ctypes.byref(moved)):
        raise Bad("the cipher refused the message")
    plain = out.raw[:moved.value]
    if not encrypt:                              # CommonCrypto leaves a wrong padding in place, without an error
        if len(plain) == len(data) or data and not plain and len(data) > 16:
            raise Bad("it does not decrypt with this key")
    return plain


def _ciphered(cipher: dict | None, values: dict, data: bytes, encrypt: bool) -> bytes:
    if not cipher:
        return data
    return aes(cipher["name"], fill(cipher["key"], values), fill(cipher["iv"], values) if "iv" in cipher else None,
               data, encrypt)


def topics(mqtt: dict, values: dict) -> tuple[str, str]:
    """(where to publish, where to listen) for the device in `values`: two exact topics."""
    out = []
    for what in ("publish", "subscribe"):
        text = words(f"mqtt.{what}", mqtt[what], values)
        if "+" in text or "#" in text or text.count("/") != mqtt[what].count("/"):   # a value brought a wildcard or a level
            raise Bad(f"mqtt.{what} would not be one exact topic")
        out.append(text)
    return out[0], out[1]


def message(mqtt: dict, action: dict, args: dict, values: dict) -> bytes:
    """The bytes an action publishes. `values` holds the session's values, the device's and fresh()."""
    m = mqtt["message"]
    values = derived(m["derive"], values)
    data = json.dumps(_built(m["json"], {k: _built(v, {}, args) for k, v in action["send"].items()}, values),
                      separators=(",", ":"), ensure_ascii=False).encode()
    data = _ciphered(m["cipher"], values, data, True)
    if not m["frame"]:
        return data
    out = b""
    for part in m["frame"]:
        (kind, value), = part.items()
        if kind == "body":
            out += data
        elif kind == "text":
            out += value.encode()
        elif kind == "crc32":
            out += struct.pack(">I", binascii.crc32(out))
        else:
            number = len(data) if kind == "size" else value if isinstance(value, int) else values[_PLACE.findall(value)[0]]
            try:
                out += struct.pack(WIDTHS[value if kind == "size" else kind], number)
            except struct.error:
                raise Bad(f"a number does not fit its {value if kind == 'size' else kind}") from None
    return out


def at(data, path: str):
    """The value at a dotted path; a text on the way is read as JSON, as devices nest it."""
    for part in path.split("."):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (ValueError, RecursionError):
                return None
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def answer(mqtt: dict, raw: bytes, values: dict, sent: dict) -> tuple[bool, object, object]:
    """(is it the answer to what was sent, its result, its error). A message that cannot be read is not ours."""
    a = mqtt["answer"]
    body, here = raw, dict(values)
    if a["frame"]:
        offset, size, body = 0, None, b""
        for i, part in enumerate(a["frame"]):
            (kind, value), = part.items()
            if kind == "body":
                after = sum(4 if k == "crc32" else v if k == "skip" else struct.calcsize(WIDTHS[k])
                            for p in a["frame"][i + 1:] for k, v in p.items())
                size = len(raw) - offset - after if size is None else size
                if size < 0 or offset + size > len(raw):
                    return False, None, None
                body = raw[offset:offset + size]
                offset += size
                continue
            width = value if kind == "skip" else 4 if kind == "crc32" else struct.calcsize(WIDTHS[value if kind == "size" else kind])
            piece = raw[offset:offset + width]
            if len(piece) < width:
                return False, None, None
            if kind == "crc32" and struct.unpack(">I", piece)[0] != binascii.crc32(raw[:offset]):
                return False, None, None
            if kind == "size":
                size = int.from_bytes(piece, "big")
            elif kind in WIDTHS:
                here[value] = int.from_bytes(piece, "big")
            offset += width
    try:
        data = json.loads(_ciphered(a["cipher"], derived(a["derive"], here), body, False))
    except (ValueError, RecursionError):         # Bad is a ValueError, as a wrong charset or JSON is
        return False, None, None
    for path, want in a["match"].items():
        got = at(data, path)
        if got is None or isinstance(got, (dict, list)) or str(got) != (
                words("match", want, sent) if isinstance(want, str) else str(want)):
            return False, None, None
    return True, at(data, a["result"]), at(data, a["error"]) if a["error"] else None


# -- for the instance that writes it -----------------------------------------------------------------------------------
def rehearse(mqtt: dict, tokens: set[str], test) -> str:
    """What the part makes of invented values, without the store or a connection: an instance checks its recipe against a
    known example before the operator is asked. JSON."""
    test = _object("test", test, {"values", "device", "action", "args", "fixed", "answer"}, {"values"})
    given = _object("test.values", test["values"], set(test["values"]) if isinstance(test["values"], dict) else set())
    if not all(isinstance(v, (str, int)) for v in given.values()):
        raise Bad("test.values are texts and numbers")
    fixed = _object("test.fixed", test.get("fixed") or {}, set(NUMBERS) | {"nonce"})
    values = {**fresh(), **fixed, **given, "device": str(test.get("device") or "device-1")}
    needed = tokens | {k for s in mqtt["steps"] for k in (*s["keep"], *(s.get("devices") or {}).get("keep", ()))}
    if missing := sorted(needed - set(given)):
        raise Bad(f"test.values needs {', '.join(missing)}: invented values, never real ones")
    out: dict = {"steps": []}
    for step in mqtt["steps"]:
        here = derived(step["derive"], values)
        out["steps"].append({"url": words("url", step["url"], here),
                             "headers": {k: words(k, v, here) for k, v in step["headers"].items()}})
    values = derived(mqtt["derive"], values)
    out["server"] = words("mqtt.server", mqtt["server"], values) if mqtt.get("server") else mqtt["servers"][0]
    out["connect"] = {k: words(k, v, values) for k, v in mqtt["connect"].items()}
    out["publish"], out["subscribe"] = topics(mqtt, values)
    if test.get("action") is not None:
        action = mqtt["actions"].get(test["action"])
        if not action:
            raise Bad(f"test.action: no action {str(test['action'])[:40]!r}")
        out["payload_hex"] = message(mqtt, action, arguments(action, test.get("args")), values).hex()
    if test.get("answer") is not None:
        try:
            raw = binascii.unhexlify(str(test["answer"]))
        except ValueError:
            raise Bad("test.answer is the answer's bytes in hex") from None
        ours, result, error = answer(mqtt, raw, values, values)
        out["answer"] = {"matches": ours, "result": result, "error": error}
    return json.dumps(out, ensure_ascii=False, indent=1)


GUIDE = """A login with `mqtt` is for a cloud service that talks to its devices over MQTT with TLS. SHAFT signs in, connects,
builds every message from what you write here and gives you only the answer's result. You never see the password, a
session, a device's key or a topic. It reaches only the service's public servers: there is no local connection, not even
as a fallback, and no field for a device's address. Do not add an action that asks a device for its network address.

secret_login(name, hosts, login, tokens, mqtt={...}), without send or expired:

login      as for any login: {"url", "headers", "query", "form" or "json"}. When the service wants a one-time code, add
           "code": the request that has it sent to the operator, and put {{code}} in the sign-in. "before" is a list of
           requests that prepare the sign-in. Both take "keep": {name: path} and "ok": {"path", "values"}.
steps      HTTPS GETs after the sign-in, in order: {"url", "headers", "derive", "keep": {name: path}}. One of them may give
           the devices: "devices": {"at": path or paths of the list, "id": path in a row, "name": path, "keep": {name: path}}.
devices    instead of that step, a fixed list: [{"id", "name"}]
derive     values made from others, for the connection and the topics: [{"name", "text": "{{a}}:{{b}}", "do": [...]}].
           do: md5 sha1 sha256 (raw digests), hex base64 upper lower unhex, hex8 (a number as 8 hex digits),
           {"hmac_sha256": "{{key}}"} (also md5, sha1), {"cut": [from, to]}, {"pick": [positions]}. Also in steps, message
           and answer.
servers    ["host:port"], the only ones ever used, by full name. With several, "server": "{{address}}" is the value the service gives.
connect    {"username", "password", "client_id" (optional, else a random one)}
publish, subscribe   one exact topic each, with {{device}} as one of its parts; no + or #
message    {"json": {...}, "derive", "cipher", "frame"}. In json, {"$value": "method"} is a field of the action, {"$json": {...}}
           is JSON kept as text inside, and {{id}} must be sent. A derived value there needs a digest.
           cipher: {"name": "aes-128-ecb" | "aes-128-cbc" | "aes-256-ecb" | "aes-256-cbc", "key": "{{key}}", "iv": "{{iv}}" for cbc}.
           frame: [{"text": "1.0"}, {"u32": "{{seq}}"}, {"u16": 7}, {"size": "u16"}, {"body": true}, {"crc32": "u32"}], big-endian.
answer     {"match": {"path.to.id": "{{id}}"}, "result": path, "error": path, "derive", "cipher", "frame"}. Its frame names the
           numbers it reads ({"u32": "sent_at"}) for derive, and takes {"skip": n}. A path goes through JSON kept as text.
actions    {name: {"kind": "read" | "command", "about": "...", "send": {the fields of message.json}, "args": {...}}}.
           args: {"min": 1, "max": 9} or {"one_of": [...]}, with "list": n for up to n of them; used alone, as "{{name}}".
           A read changes nothing on the device. When in doubt it is a command. The operator reads every message.

Made anew each time: {{now}} (seconds), {{now_ms}}, {{id}}, {{seq}}, {{random}}, {{nonce}}, and {{device}}.

Before you ask the operator, check it with invented values: test={"values": {every token and kept value}, "device", "action",
"args", "fixed": {"now": 1700000000, "id": 12345, "seq": 1, "random": 2, "nonce": "abc"}, "answer": hex}. It stores nothing and returns the
requests, topics and bytes, to compare with what the service's own library makes of the same values.

Then the operator, in your settings › Keys: they read it, type the password (and the code), pick the devices and choose whether
commands are allowed. Any change to a login with mqtt waits for them again, devices and commands too.
Use it with cloud_read(login, action, device, args) and cloud_command(...). Do not use a library that opens its own
connections: your sandbox carries none, and such libraries often look for the device on the local network."""

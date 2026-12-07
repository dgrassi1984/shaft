"""Tailnet grants: the tailnet host:port pairs the operator lets one instance call (SHAFT_TAILNET_GRANTS).

The one exception to "nothing of the operator's is reachable": a granted host:port is reached only through
http_request with one of the instance's keys, never from its sandbox (broker.py). The grants are one supervisor
setting, a JSON object {"<instance>": ["<host>:<port>", …]}; this module reads it, says which of an instance's keys
go to each granted host, and changes one instance's list (`shaft tailnet`, the apps' Access) through the settings
file with compare-and-set on what it read, so two editors never overwrite each other. Key names only, never a value.
"""
from __future__ import annotations

import json
import os
import re

from . import core

KEY = "SHAFT_TAILNET_GRANTS"
SERVICES = ("api", "web")   # the long-running services that hold the grants (the knob's services, less runs)
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")


def parse(s: str) -> dict[str, frozenset[tuple[str, int]]]:
    """SHAFT_TAILNET_GRANTS: {"<instance>": ["<host>:<port>", …]} -> {instance: {(host, port), …}}."""
    grants = json.loads(s)
    if not isinstance(grants, dict):
        raise ValueError('must be a JSON object: {"<instance>": ["<host>:<port>", …]}')
    out = {}
    for name, hosts in grants.items():
        if not NAME_RE.match(str(name)) or not isinstance(hosts, list):
            raise ValueError(f'must be {{"<instance>": ["<host>:<port>", …]}}, not {name!r}: {hosts!r}')
        out[name] = frozenset(host_port(h) for h in hosts)
    return out


def host_port(h) -> tuple[str, int]:
    """One "<host>:<port>" as (host, port): the host lowercased, without a trailing dot. ValueError otherwise."""
    if not isinstance(h, str):
        raise ValueError(f"{h!r} is not host:port (e.g. box.tailnet-name.ts.net:443)")
    host, _, port = h.rpartition(":")          # verbatim, as the broker always parsed it: " box:443 " is refused
    host = host.removesuffix(".").lower()
    if not HOST_RE.fullmatch(host) or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"{h!r} is not host:port (e.g. box.tailnet-name.ts.net:443)")
    return host, int(port)


def _text(grants: dict[str, frozenset[tuple[str, int]]]) -> str:
    """The setting's value for these grants: instances and their hosts sorted, so the same grants read the same."""
    return json.dumps({n: [f"{h}:{p}" for h, p in sorted(grants[n])] for n in sorted(grants) if grants[n]})


def now() -> tuple[dict[str, frozenset[tuple[str, int]]], str, str | None]:
    """(the grants as a fresh process would read them, where they come from — env / file / default —, why the value
    there is unusable, or None). An unusable value reads as no grant, as the broker's knob does."""
    problems = []
    for source, raw in (("env", os.environ.get(KEY)), ("file", core.settings_file().get(KEY))):
        if raw is None:
            continue
        try:
            return parse(raw), source, "; ".join(problems) or None
        except (ValueError, TypeError) as e:    # as core.resolve: warned about, and the next layer used
            problems.append(f"{KEY} in the {'environment' if source == 'env' else 'settings file'} is invalid "
                            f"({e}), so it is not used")
    return {}, "default", "; ".join(problems) or None


def not_live() -> list[str]:
    """The running services (api, web) that hold other grants than the ones saved: they pick them up at a restart."""
    from . import version
    want, _, _ = now()
    out = []
    for svc in SERVICES:
        rec = version.service(svc, stale=False)
        if not rec:
            continue                               # not running: it reads the file when it starts
        held = (rec.get("knobs") or {}).get(KEY)
        if held is None or held.get("source") == "env":
            continue                               # never read it yet (reads it then), or its environment sets it
        try:
            had = parse(held.get("raw", "{}"))
        except (ValueError, TypeError):
            had = {}
        if {n: v for n, v in had.items() if v} != {n: v for n, v in want.items() if v}:
            out.append(svc)
    return out


def keys_for(name: str, host: str) -> list[str]:
    """The names of `name`'s keys that may be sent to `host` (a granted host is reached only with one)."""
    store = core.read_secrets(core.instance_root(name))
    return sorted(k for k, e in store.items() if host in [str(x).lower() for x in e.get("hosts") or []])


def access(name: str) -> dict:
    """{hosts: [{host, port, keys}], not_live, problem, editable}: what the apps' Access shows for `name`."""
    grants, source, problem = now()
    hosts = [{"host": h, "port": p, "keys": keys_for(name, h)} for h, p in sorted(grants.get(name, ()))]
    return {"hosts": hosts, "not_live": not_live(), "problem": problem, "editable": KEY not in os.environ}


def change(name: str, action: str, what: str = "", who: str = "operator") -> str:
    """Grant or revoke one host:port for `name`, or (action "off") every one. Returns what changed, in a line.
    Raises settings.Refused (a value changed meanwhile, the environment sets it) or ValueError (not host:port)."""
    from . import settings
    core.instance_root(name)                       # raises for an unknown instance
    if KEY in os.environ:
        raise settings.Refused(f"{KEY} is set in this process's environment, which wins over the settings file: "
                               "change it there")
    raw = settings.file_values().get(KEY)
    try:
        grants = dict(parse(raw)) if raw is not None else {}
    except (ValueError, TypeError) as e:
        raise settings.Refused(f"{KEY} in {core.SETTINGS_FILE} is invalid ({e}): fix it with shaft settings") from None
    held = set(grants.get(name, ()))
    if action == "off":
        target, said = set(), f"{name}: every tailnet host revoked"
    else:
        pair = host_port(what.strip())
        shown = f"{pair[0]}:{pair[1]}"
        if action == "grant":
            target, said = held | {pair}, f"{name} may call {shown} (with one of its keys)"
        elif action == "revoke":
            target, said = held - {pair}, f"{name} may no longer call {shown}"
        else:
            raise ValueError(f"unknown action {action!r}: grant, revoke or off")
    if target == held:
        return f"{name}: nothing to change"
    grants[name] = frozenset(target)
    text = _text(grants)
    settings.set_values({KEY: None if text == "{}" else text}, expect={KEY: raw}, who=who)
    late = not_live()
    return said + (f" · not live yet in {', '.join(late)}: restart "
                   + ", ".join(settings.RESTART[s] for s in late) + "; cycles read it when they start" if late else "")


def command(target: str | None = None, action: str | None = None, what: str | None = None) -> int:
    """`shaft tailnet`: alone, every instance's grants; '<name>' its grants with the keys that go there;
    '<name> grant|revoke HOST:PORT' or '<name> off' changes them."""
    from . import settings
    grants, source, problem = now()
    if problem:
        print(f"warning: {problem}")
    if not target:
        if not any(grants.values()):
            print("no tailnet grants" + (f" ({source})" if source != "default" else ""))
        for name in sorted(grants):
            for h, p in sorted(grants[name]):
                print(f"{name}: {h}:{p}")
        return 0
    if action:
        if action in ("grant", "revoke") and not what:
            print(f"usage: shaft tailnet {target} {action} HOST:PORT")
            return 2
        try:
            print(change(target, action, what or ""))
        except (settings.Refused, ValueError) as e:
            print(f"refused: {e}")
            return 1
        return 0
    a = access(target)
    if not a["hosts"]:
        print(f"{target}: no tailnet host granted")
    for row in a["hosts"]:
        keys = ", ".join(row["keys"]) or "none: requests to it are refused until a key names this host"
        print(f"{target}: {row['host']}:{row['port']} · keys: {keys}")
    if a["not_live"]:
        print(f"not live yet in {', '.join(a['not_live'])}")
    return 0

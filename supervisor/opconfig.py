"""The operator's edits of an instance's config.env and drive.md: `shaft config` and `shaft drive`,
which the web UI's Config and Drive pages run. Stdlib only.

config.env has two writers, the operator and the instance (the broker's set_config); both write under
core.config_lock, so neither loses the other's line. An edit here:
  - changes only the lines it names (core.config_with on the file as it is now), every other line and comment kept;
  - writes the line as set_config would, plus "# <operator>, <date>" (its old inline comment is left to git: a stale
    comment on a changed value is a lie);
  - is refused if a value is no longer what the editor saw (`expect`), naming what it is now;
  - is committed at once, as the operator's (runner._commit_outside_config), when the instance is free; while it runs,
    the edit stays in the file and the run commits it as the operator's before its own commit — the gate undoes only
    the instance's set_config lines, so it cannot take this one for the instance's (kiln, 2026-10-13).
drive.md has one writer, the operator: replaced whole, with the same compare-and-set (its sha256), committed the same
way (runner._commit_outside_drive, which also tells the instance in its journal).

Secrets stay CLI-only (`shaft secret`): a key whose name says it holds one is shown masked and is not set here.
"""
from __future__ import annotations

import ast
import hashlib
import re
from datetime import date
from pathlib import Path

from .core import (TEMPLATE, UnsafePath, config_lock, config_set_line, config_values, config_with, instance_config,
                   instance_root, log, safe_read, safe_read_bytes, safe_write)
from .watch import CONFIG_KEYS as WATCH_KEYS, MODES as WATCH_MODES

# A key that holds a secret by its name: *_KEY, *_TOKEN, or SECRET/PASSWORD anywhere — not MAX_TOKENS_STEP or
# LLM_CONTEXT_TOKENS, which a first, looser pattern hid as secrets (live, 2026-10-19).
SECRET_KEY = re.compile(r"(?:^|_)(?:KEY|TOKEN)$|SECRET|PASSWORD|PASSPHRASE")
LOCAL_URL = "http://127.0.0.1:8780/v1"              # SHAFT's own model server (the template's default)
# Voice and progress settings: defaults when config.env does not set them. The app shows its Talk button
# only for VOICE_MODE "on"; "" for VOICE_REASONING_EFFORT means its LLM_REASONING_EFFORT.
VOICE_DEFAULTS = {"VOICE_MODE": "off", "VOICE_REASONING_EFFORT": "", "READING_PROGRESS": "on"}
VOICE_MODES = ("on", "off")


class Refused(Exception):
    pass


def _key(line: str) -> str | None:
    k, eq, _ = line.partition("=")
    return k.strip() if eq and k.strip().isidentifier() else None


def _comments(text: str) -> dict[str, str]:
    """Each key's help: the comment block right above its line (or above the run of keys it belongs to), plus the
    line's own inline comment."""
    return {key: help_text for key, (help_text, _) in _comments_with_blocks(text).items()}


def _comments_with_blocks(text: str) -> dict[str, tuple[str, bool]]:
    """Each key's help and whether it has a comment block above it."""
    out, block, after_key = {}, [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            if after_key:                            # a new block starts after a run of keys
                block, after_key = [], False
            block.append(s.lstrip("#").strip())
            continue
        if not s:
            block, after_key = [], False
            continue
        if key := _key(line):
            after_key = True
            inline = line.partition("=")[2]
            inline = inline.split('"', 2)[2] if inline.strip().startswith('"') else inline
            inline = inline.partition("#")[2].strip()
            out[key] = (" ".join(block + ([f"({inline})"] if inline else [])), bool(block))
            # the block stays for the next keys in the same run (one comment over several lines of keys)
    return out


def _template_text() -> str:
    try:
        return (TEMPLATE / "config.env").read_text()
    except OSError:
        return ""


# Backends that are not a plan: what the apps call them.
BACKEND_LABELS = {"openrouter": "OpenRouter (billed per call)", "claude": "Claude API (billed per call)",
                  "custom": "Custom endpoint (billed per call)", "selfhosted": "Self-hosted",
                  "local": "SHAFT's own server", "other": "Not offered any more"}


def backend_label(backend_id: str) -> str:
    from . import planchannel
    return planchannel.backend_label(backend_id) if backend_id in planchannel.PROVIDERS else BACKEND_LABELS[backend_id]


def backend(model: str) -> str:
    """What runs `model`: a subscription plan driven through its own CLI (codex, claudecode, grok, antigravity), a cloud
    API billed per call (openrouter, claude, custom), a self-hosted server, SHAFT's own server, or "other" (a model no
    longer offered). The apps offer the backend first and the models of the chosen backend under it."""
    from . import cloudllm, planchannel, selfhosted
    if prefix := planchannel.prefix(model):
        return prefix
    if selfhosted.serves(model):        # before the cloud models, as the broker routes it
        return "selfhosted"
    if model in cloudllm.CLOUD_MODELS:
        return "openrouter" if model.startswith("openrouter/") else "custom" if model.startswith("custom/") else "claude"
    if model and model == config_values(_template_text()).get("LLM_MODEL"):
        return "local"
    return "other"


def model_choices() -> list[dict]:
    """The models an instance may run on: SHAFT_CLOUD_MODELS and the self-hosted servers through the broker, or SHAFT's
    own server — each with the LLM_BASE_URL it needs and its backend (backend())."""
    from . import cloudllm, planchannel, selfhosted
    out = [{"model": m, "base_url": "broker", "label": f"{m} (cloud)"} for m in cloudllm.CLOUD_MODELS]
    out += [{"model": m, "base_url": "broker", "label": f"{m} ({planchannel.label(m)} plan)"} for m in planchannel.models()]
    out += [{"model": f"{s}/bonsai2", "base_url": "broker", "label": f"{s}/bonsai2 (self-hosted)"}
            for s in selfhosted.SERVERS]
    local = config_values(_template_text()).get("LLM_MODEL")
    if local:
        out.append({"model": local, "base_url": LOCAL_URL, "label": f"{local} (SHAFT's own server)"})
    for c in out:
        c["backend"] = backend(c["model"])
    return out


def base_url_for(model: str) -> str | None:
    from . import cloudllm, planchannel, selfhosted
    if model in cloudllm.CLOUD_MODELS or model in planchannel.models() or selfhosted.serves(model):
        return "broker"
    if model == config_values(_template_text()).get("LLM_MODEL"):
        return LOCAL_URL
    return None


# Bonsai chat-template levels, probed 2026-11-13.
BONSAI_EFFORTS = (("low", "medium", "xhigh"), "xhigh")


def model_efforts(model: str) -> tuple[tuple[str, ...], str | None] | None:
    from . import cloudllm, planchannel, selfhosted
    if model and (model == config_values(_template_text()).get("LLM_MODEL")
                  or (selfhosted.serves(model) and model.partition("/")[2] == "bonsai2")):
        return BONSAI_EFFORTS
    if planchannel.serves(model):
        return planchannel.efforts(model)
    return cloudllm.efforts(model) if model else None


def effort_choices(root: Path, model: str | None) -> tuple[str, ...] | None:
    """The instance's text-parsed CHOICES intersected with the model's canonical levels."""
    try:
        text = safe_read(root, "shaft/config.py")   # the instance writes it: never read through a link
    except (OSError, UnsafePath, ValueError):
        return None
    try:
        tree = ast.parse(text)
        value = next((node.value for node in tree.body
                      if isinstance(node, (ast.Assign, ast.AnnAssign))
                      and any(isinstance(target, ast.Name) and target.id == "CHOICES"
                              for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))), None)
        choices = ast.literal_eval(value) if value is not None else {}
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return None
    got = choices.get("LLM_REASONING_EFFORT") if isinstance(choices, dict) else None
    if not isinstance(got, (tuple, list)):
        return None
    known = model_efforts(model) if model else None
    if known is None:
        return None
    from .effortcatalog import ORDER
    return tuple(level for level in ORDER if level in got and level in known[0])


def fields(name: str) -> list[dict]:
    """Every key the instance's config.env sets, then every key the template documents that it does not, with its
    value, its help and what values it takes."""
    root = instance_root(name)
    text = safe_read(root, "config.env", "")
    tmpl = _template_text()
    values = config_values(text)
    defaults = {**dict.fromkeys(WATCH_KEYS.values(), "off"), **VOICE_DEFAULTS, **config_values(tmpl)}
    helps, tmpl_helps = _comments_with_blocks(text), _comments(tmpl)
    order = list(dict.fromkeys([k for l in text.splitlines() if (k := _key(l))] +
                               [k for l in tmpl.splitlines() if (k := _key(l))] + list(VOICE_DEFAULTS) +
                               list(WATCH_KEYS.values())))
    efforts = effort_choices(root, values.get("LLM_MODEL", defaults.get("LLM_MODEL")))
    out = []
    for key in order:
        secret = bool(SECRET_KEY.search(key))
        own_help, has_block = helps.get(key, ("", False))
        known_help = tmpl_helps.get(key) or VOICE_HELP.get(key) or WATCH_HELP.get(key) or ""
        if key == "READING_PROGRESS":
            known_help = f"Tell {name} what you have opened. {known_help}"
        help_text = own_help or known_help
        if own_help and not has_block and known_help:
            help_text = f"{known_help} {own_help}"
        f = {"key": key, "set": key in values, "value": values.get(key, ""), "default": defaults.get(key),
             "help": help_text, "secret": secret, "choices": None,
             "numeric": bool(re.fullmatch(r"\d+", defaults.get(key, "") or values.get(key, "") or "x"))}
        if secret:
            f["value"] = "(set, hidden)" if values.get(key) else "(empty)"
        if key == "LLM_MODEL":
            f["choices"] = [c["model"] for c in model_choices()]
            # The web page groups them by backend; the current value too, which may be a model no longer listed
            f["groups"] = {m: backend_label(backend(m)) for m in f["choices"] + [f["value"]] if m}
        elif key == "LLM_REASONING_EFFORT" and efforts is not None:
            f["choices"] = list(efforts)
        elif key in ("VOICE_MODE", "READING_PROGRESS"):
            f["choices"] = list(VOICE_MODES)
        elif key == "VOICE_REASONING_EFFORT" and efforts is not None:
            f["choices"] = [""] + list(efforts)
        elif key in WATCH_KEYS.values():
            f["choices"] = list(WATCH_MODES)
        out.append(f)
    return out


VOICE_HELP = {"VOICE_MODE": "Voice mode offered for this instance: on shows the Talk button in the apps.",
              "VOICE_REASONING_EFFORT": "Reasoning effort on spoken turns; empty: its LLM_REASONING_EFFORT.",
              "READING_PROGRESS": "Which messages reached a screen or were marked read, which documents you opened, "
                                  "which proposals you answered. Never taken as read or approved."}


_WAKE = "wake (the note also wakes it, at most once per SHAFT_WATCH_WAKE_MIN"
WATCH_HELP = {"WATCH_MAIL": f"New mail on your granted labels: off, inbox (a note in its inbox) or {_WAKE}).",
              "WATCH_CALENDAR": f"Changes on your granted calendars: off, inbox (a note in its inbox) or {_WAKE}).",
              "WATCH_GCHAT": f"New messages in your granted Google Chat: off, inbox (a note with their text in its "
                             f"inbox) or {_WAKE}; your own messages alone never wake it).",
              "WATCH_MESSENGER": f"New messages in your granted Signal and WhatsApp conversations: off, inbox (a note "
                                 f"with their text in its inbox) or {_WAKE}; your own messages alone never wake it).",
              "WATCH_MEETINGS": "Newly ready meetings on granted accounts: off, inbox (a marked transcript page), "
                                "or wake (the note also wakes the instance)."}


def voice_mode(cfg: dict) -> str:
    """"on" or "off": whether the apps offer voice for an instance with this config (anything but "on" is off)."""
    return "on" if cfg.get("VOICE_MODE", VOICE_DEFAULTS["VOICE_MODE"]) == "on" else "off"


def _check(name: str, root: Path, key: str, value: str, model: str | None) -> None:
    if SECRET_KEY.search(key):
        raise Refused(f"{key} looks like a secret: keys go in with `shaft secret {name} set …`, never config.env")
    if key == "LLM_MODEL" and base_url_for(value) is None:
        raise Refused(f"{value!r} is not a model an instance may run on: "
                      + ", ".join(c["model"] for c in model_choices()))
    if key in ("LLM_REASONING_EFFORT", "VOICE_REASONING_EFFORT") and value and effort_choices(root, model) == ():
        raise Refused(f"{model} takes no reasoning effort its shaft/config.py accepts: unset {key}, not {value!r}")
    if key == "LLM_REASONING_EFFORT" and (efforts := effort_choices(root, model)) is not None and value not in efforts:
        raise Refused(f"LLM_REASONING_EFFORT must be one of {', '.join(efforts)} (its shaft/config.py and {model}), not {value!r}")
    if key in ("VOICE_MODE", "READING_PROGRESS") and value not in VOICE_MODES:
        raise Refused(f"{key} is on or off, not {value!r}")
    if key in WATCH_KEYS.values() and value not in WATCH_MODES:
        raise Refused(f"{key} is {', '.join(WATCH_MODES[:-1])} or {WATCH_MODES[-1]}, not {value!r}")
    if key == "VOICE_REASONING_EFFORT" and value and (efforts := effort_choices(root, model)) is not None and value not in efforts:
        raise Refused(f"VOICE_REASONING_EFFORT must be empty (its LLM_REASONING_EFFORT) or one of {', '.join(efforts)} "
                      f"(its shaft/config.py and {model}), not {value!r}")
    numeric = re.fullmatch(r"\d+", config_values(_template_text()).get(key, "") or "x")
    if numeric and not re.fullmatch(r"\d+", value):
        raise Refused(f"{key} is a whole number, not {value!r}")


def coupled(key: str) -> list[str]:
    """Keys a set of `key` also writes (set_values): a page showing them must refresh them with it."""
    return ["LLM_BASE_URL", "LLM_REASONING_EFFORT", "VOICE_REASONING_EFFORT"] if key == "LLM_MODEL" else []


def set_values(name: str, changes: dict[str, str | None], expect: dict[str, str | None] | None = None) -> dict:
    """Set (a value) or unset (None) keys in one write and one commit. `expect`: key -> the value the editor saw
    (None: not set). Returns {"changed", "committed", "notes"}; raises Refused with the reason."""
    root = instance_root(name)
    changes = dict(changes)
    if "LLM_MODEL" in changes and changes["LLM_MODEL"] is not None and "LLM_BASE_URL" not in changes:
        changes["LLM_BASE_URL"] = base_url_for(changes["LLM_MODEL"])      # a model switch is never half-applied
    current = instance_config(name)
    model = changes.get("LLM_MODEL", current.get("LLM_MODEL"))
    expect = dict(expect or {})
    reset_notes = []
    if changes.get("LLM_MODEL") is not None and model != current.get("LLM_MODEL"):
        choices = effort_choices(root, model)
        for key in ("LLM_REASONING_EFFORT", "VOICE_REASONING_EFFORT"):
            old = current.get(key)
            if key in changes or not old or choices is None or old in choices:
                continue
            if key == "VOICE_REASONING_EFFORT":
                changes[key] = ""
                reset_notes.append(f"{key} reset to empty (its LLM_REASONING_EFFORT): {model} does not take {old}")
            elif not choices:
                changes[key] = None
                reset_notes.append(f"{key} unset: {model} takes no reasoning effort")
            else:
                default = config_values(_template_text()).get(key)
                model_default = model_efforts(model)[1]
                changes[key] = default if default in choices else model_default if model_default in choices else choices[0]
                reset_notes.append(f"{key} reset to {changes[key]}: {model} does not take {old}")
            expect.setdefault(key, old)
    who = current.get("OPERATOR_NAME") or "operator"
    lines = {}
    for key, value in changes.items():
        if value is None:
            if SECRET_KEY.search(key):
                raise Refused(f"{key} looks like a secret: `shaft secret {name} delete …`")
            lines[key] = None
            continue
        _check(name, root, key, value, model)
        try:
            lines[key] = config_set_line(key, value, f"{who}, {date.today().isoformat()}")
        except ValueError as e:
            raise Refused(str(e)) from None
    path = root / "config.env"
    with config_lock(path):
        text = safe_read(root, "config.env", "")
        now = config_values(text)
        for key, saw in (expect or {}).items():
            if now.get(key) != saw:
                raise Refused(f"{key} changed since you looked: it is now "
                              + (repr(now[key]) if key in now else "not set") + f" (you saw {saw!r})")
        changed = []
        for key, line in lines.items():
            if (line is None and key not in now) or (line is not None and now.get(key) == changes[key]):
                continue                             # already so: the line (and its comment) stays as it is
            text = config_with(text, key, line)
            changed.append(key)
        if not changed:
            return {"changed": [], "committed": False, "notes": ["nothing to change"]}
        safe_write(root, "config.env", text)
    changed.sort()
    log(f"{name}: config.env {', '.join(f'{k}={changes[k]!r}' if changes[k] is not None else f'{k} unset' for k in changed)}"
        " by the operator")
    return {"changed": changed, "committed": _commit(name, root, "config"), "notes": reset_notes}


def _commit(name: str, root: Path, what: str) -> bool | str:
    """Commit the operator's edit now if the instance is free: True if committed, False if it is running (its run
    commits it), or why committing failed — the edit is written either way, and the next run or `shaft update`
    commits it as the operator's."""
    from . import runner
    try:
        with runner.run_lock(name, wait=False, kind=f"operator {what} edit"):
            if what == "config":
                runner._commit_outside_config(name, root, [])
            else:
                runner._commit_outside_drive(name, root)
        return True
    except runner.Busy:
        return False
    except (Exception, SystemExit) as e:          # the file is written: say so, never report the edit as refused
        log(f"{name}: operator {what} edit written but not committed: {e}")
        return f"written, not committed ({e}); its next run or shaft update commits it as yours"


def drive(name: str) -> tuple[str | None, str]:
    """(drive.md's text or None, its sha256 — "none" when there is no file)."""
    try:
        data = safe_read_bytes(instance_root(name), "drive.md")   # never through a link
    except (OSError, UnsafePath):
        return None, "none"
    return data.decode(errors="replace"), hashlib.sha256(data).hexdigest()


def set_drive(name: str, text: str | None, expect_sha: str) -> dict:
    """Replace drive.md (None removes it: the default drive applies), if it is still what the editor saw."""
    root = instance_root(name)
    with config_lock(root / "drive.md"):
        _, now = drive(name)
        if now != expect_sha:
            raise Refused("drive.md changed since you looked: reload it")
        if text is None:
            (root / "drive.md").unlink(missing_ok=True)
        else:
            if not text.strip():
                raise Refused("an empty drive.md: remove it instead (the default drive applies)")
            safe_write(root, "drive.md", text.rstrip("\n") + "\n")
    log(f"{name}: drive.md {'removed' if text is None else 'changed'} by the operator")
    return {"committed": _commit(name, root, "drive")}


# -- `shaft config` / `shaft drive` ---------------------------------------------------------------------------------
def config_command(name: str, action: str | None, items: list[str], expect: list[str], expect_unset: list[str]) -> int:
    instance_root(name)
    if not action:
        for f in fields(name):
            mark = "" if f["set"] else "  (not set; template: " + str(f["default"]) + ")"
            print(f"{f['key']}={f['value']}{mark}")
        return 0
    try:
        if action == "set":
            pairs = [i.partition("=") for i in items]
            if not pairs or any(not eq for _, eq, _ in pairs):
                print("usage: shaft config <name> set KEY=VALUE [KEY=VALUE …]")
                return 2
            changes = {k.strip(): v for k, _, v in pairs}
        else:
            if not items:
                print("usage: shaft config <name> unset KEY [KEY …]")
                return 2
            changes = {k.strip(): None for k in items}
        saw = {k.strip(): v for k, _, v in (e.partition("=") for e in expect)} | {k: None for k in expect_unset}
        r = set_values(name, changes, saw)
    except Refused as e:
        print(f"refused: {e}")
        return 1
    if not r["changed"]:
        print(f"{name}: nothing to change")
        return 0
    print(f"{name}: {', '.join(r['changed'])} changed · " + _committed_text(r["committed"])
          + "".join(f" · {n}" for n in r["notes"]))
    return 0


def _committed_text(committed: bool | str) -> str:
    if committed is True:
        return "committed as the operator's"
    if committed is False:
        return "it is running now: its run commits this as the operator's before its own commit"
    return committed


def drive_command(name: str, action: str | None, file: str | None, expect_sha: str | None) -> int:
    instance_root(name)
    text, sha = drive(name)
    if not action:
        print(f"sha256 {sha}")
        print(text if text is not None else "(no drive.md: the default drive applies)")
        return 0
    if not expect_sha:
        print("--expect-sha is required (shaft drive <name> prints it)")
        return 2
    try:
        if action == "remove":
            r = set_drive(name, None, expect_sha)
        else:
            if not file:
                print("usage: shaft drive <name> set --file FILE --expect-sha SHA")
                return 2
            r = set_drive(name, Path(file).read_text(), expect_sha)
    except (Refused, OSError) as e:
        print(f"refused: {e}")
        return 1
    print(f"{name}: drive.md {'removed' if action == 'remove' else 'written'} · " + _committed_text(r["committed"]))
    return 0

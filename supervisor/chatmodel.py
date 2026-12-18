"""The model a chat's reply runs on when the operator picks one in the chat: for the next message only, or for the whole
conversation. The instance's own setting (config.env) is never written: its cycles, its sleep and its other
conversations stay on its model. The reply is a process of its own, given the model in its environment, and is sent the
conversation as any reply is: changing the model loses nothing that was said.

A pick is {"model", "effort"} (effort None: the level the model takes closest to the instance's own setting), kept on the
chat: `model` for the conversation, `model_once` for its next message. web_chat copies it onto the message when it is
sent, so a later change never moves a message already sent."""
from __future__ import annotations

from . import opconfig
from .core import config_values, instance_config, instance_root


class Refused(ValueError):
    """The model or effort cannot be used for a reply; the message says why."""


def _own(name: str) -> tuple[str, str | None]:
    cfg = instance_config(name)
    return cfg.get("LLM_MODEL", ""), cfg.get("LLM_REASONING_EFFORT") or None


def display_name(model: str) -> str:
    from . import planchannel
    return planchannel.unprefix(model) if planchannel.serves(model) else model


def _default_effort(efforts: tuple[str, ...], model: str, own: str | None) -> str | None:
    """As a model switch in the settings picks it (opconfig.set_values)."""
    template = config_values(opconfig._template_text()).get("LLM_REASONING_EFFORT")
    known = opconfig.model_efforts(model)
    return next((e for e in (own, template, known[1] if known else None) if e in efforts),
                efforts[0] if efforts else None)


def pick(name: str, model, effort=None) -> dict:
    """The pick as a chat keeps it; Refused when the instance may not run on it."""
    if not isinstance(model, str) or not model or not (effort is None or isinstance(effort, str)):
        raise Refused("name a model, and an effort or none")
    own, _ = _own(name)
    if opconfig.base_url_for(model) is None:
        raise Refused(f"{model} is not a model {name} can use now: pick another in the model menu")
    if opconfig.backend(model) == "local" and model != own:
        # The scheduler's use of SHAFT's own server goes by config.env: a reply would contend with it unseen.
        raise Refused(f"{model} runs on SHAFT's own server: choose it in {name}'s settings, not for one chat")
    efforts = opconfig.effort_choices(instance_root(name), model)
    if effort and effort not in (efforts or ()):
        raise Refused(f"{display_name(model)} does not take the effort {effort}"
                      + (f": {', '.join(efforts)}" if efforts else ""))
    return {"model": model, "effort": effort or None}


def key(sel: dict | None) -> tuple | None:
    """What two messages must share to be answered by one reply."""
    return (sel["model"], sel.get("effort")) if sel else None


def env(name: str, sel: dict) -> dict[str, str]:
    """The environment of a reply on this pick, checked again now: the menu may have changed since it was made. An
    effort is always given, since an empty one leaves config.env's, which the model may not take."""
    sel = pick(name, sel.get("model"), sel.get("effort"))
    model = sel["model"]
    efforts = opconfig.effort_choices(instance_root(name), model) or ()
    own = instance_config(name)
    effort = sel["effort"] or _default_effort(efforts, model, own.get("LLM_REASONING_EFFORT"))
    # a model that takes none: the agent's own default, which its channel drops, as when the setting is unset
    effort = effort or "medium"
    spoken = own.get("VOICE_REASONING_EFFORT")
    return {"LLM_MODEL": model, "LLM_BASE_URL": opconfig.base_url_for(model), "LLM_REASONING_EFFORT": effort,
            "VOICE_REASONING_EFFORT": spoken if spoken in efforts and not sel["effort"] else effort}


def shown(sel: dict | None) -> dict | None:
    """A pick as the apps get it."""
    if not sel:
        return None
    return {"model": sel["model"], "name": display_name(sel["model"]), "effort": sel.get("effort"),
            **({"once": True} if sel.get("once") else {}),
            **({"fallback": display_name(sel["fallback"])} if sel.get("fallback") else {})}


def menu(name: str) -> dict:
    """What the chat's model menu offers: the instance's own model, then every model by backend, each with the efforts
    it takes ([] when it takes none)."""
    from .app_api import model_menu
    own, own_effort = _own(name)
    root = instance_root(name)
    choices, backends = model_menu(own)
    out = []
    for c in choices:
        if c["model"] != own and c["backend"] in ("local", "other"):
            continue
        out.append({"model": c["model"], "name": c["name"], "backend": c["backend"],
                    "efforts": list(opconfig.effort_choices(root, c["model"]) or ())})
    used = {c["backend"] for c in out}
    return {"own": {"model": own, "name": display_name(own), "effort": own_effort},
            "backends": [b for b in backends if b["id"] in used], "choices": out}

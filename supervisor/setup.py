"""What the Mac app's setup shows and says about a new instance (docs/app-api.md §18). Stdlib only.

  access(name)        what the operator has granted it, shaped for the app's Access step: from web_config.access (the
                      readers the CLI verbs use) plus the shared browser, the web-search key and a Telegram bot —
                      whether a key is set, never its value.
  telegram_status(name)  where its Telegram stands for the app's Access step: its bot, whether an account is paired
                      and whether the Telegram service runs (§18.5).
  opening_text(name)  the hidden opening the setup sends last (POST /app/v1/setup/hello/<n> → web_chat.opening): who
                      the operator is, its drive, what it may reach, and the request to introduce itself.
"""
from __future__ import annotations

import json

from . import core


def access(name: str) -> dict:
    """{instance, folders: [{label, path}], folder, browser: {installed, run}, web_search, telegram, mail, calendar, drive, docs, chat, meetings, meetings_unfiled,
    claude_notes, reminders, event_threads, event_threads_quiet, location, ask_first, printing, printers, printers_problem,
    browser_tabs, screen, messengers, shortcuts, shortcuts_available, shortcuts_problem, google_accounts, mail_watch}: mail_watch the labels chosen for its mail watch; meetings lists granted filed accounts
    when present; claude_notes is whether its inbox takes notes from the operator's Claude sessions; shortcuts are the
    granted Shortcuts ({id, name, present}), shortcuts_available this Mac's ({id, name}) and shortcuts_problem why
    they could not be listed, or null; tailnet {hosts: [{host, port, keys}], not_live, problem, editable} (§18.6)."""
    from . import browser, google, ssh, tailnet, telegram, web_config
    a = web_config.access(name)
    filed = [g for g in a["meetings"] if g["account"] is not None]
    env = core.secrets_env()
    return {"instance": name, "folders": a["shared"],
            "folder": a["shared"][0]["path"] if a["shared"] else None,   # the first: for apps before v0.108.0
            "folders_writable": True,   # a folder grant takes `writable`
            # one Chromium for every instance; an instance browses from inside `run` (supervisor/browser.py)
            "browser": {"installed": browser.version(), "run": "run" not in a["tools_off"]},
            "web_search": bool(env.get("SCRAPEBADGER_API_KEY")),
            "telegram": bool(env.get(telegram.token_key(name))),
            "mail": [{"account": g["account"], "label": g["label"], "all": g["label"] == "*",   # "*": the whole mailbox
                      "draft": bool(g.get("draft"))} for g in a["mail"]],
            # labels chosen for the mail watch (core.mail_watch): an account listed here is watched under these alone
            "mail_watch": [{"account": w["account"], "label": w["label"]} for w in a.get("mail_watch", [])],
            "calendar": [{"account": g["account"], "calendar": g["calendar"], "name": g["name"],
                          "write": bool(g.get("write"))} for g in a["calendar"]],
            "drive": [{"account": g["account"], "reach": g["reach"]} for g in a["gdrive"]],
            "docs": a["docs"],
            # send: drafts it may write for the operator to send as himself, on his request (outbox.py)
            "chat": [{"account": g["account"], "send": bool(g.get("send")), "signed": bool(g.get("signed"))}
                     for g in a["gchat"]],
            **({"meetings": filed} if filed else {}),
            "meetings_unfiled": {"account": None} in a["meetings"],
            # the document archive (archive_access.py): all of it, or some sections; null while it cannot be read
            "archive": a.get("archive"),
            "claude_notes": a["claude_notes"], "reminders": a["reminders"], "event_threads": a["event_threads"],
            "event_threads_quiet": a["event_threads_quiet"],
            "ask_first": a["ask_first"], "allowances": a["allowances"],
            "location": a["location"], "printing": a["printing"],
            # the operator's reMarkable (remarkable.py): this instance's switch and whether the tablet is paired
            "remarkable": a["remarkable"],
            "apple_reminders": a["apple_reminders"],
            "printers": a.get("printers", []), "printers_problem": a.get("printers_problem"),
            "browser_tabs": a["browser_tabs"],
            "screen": a["screen"],   # the operator's Mac screen (screen.py): on, alone, never apps, linked Macs
            "messengers": a["messengers"],   # Signal and WhatsApp on this Mac: what each needs, what is granted
            "shortcuts": a["shortcuts"], "shortcuts_available": a["shortcuts_available"],
            "shortcuts_problem": a["shortcuts_problem"],
            "ssh": ssh.shown(name),
            # tailnet host:port it may call with one of its keys (tailnet.py): key names only, never a value
            "tailnet": tailnet.access(name),
            "google_accounts": [_google_account(alias, data) for alias, data in sorted(a["google_accounts"].items())]}


def _google_account(alias: str, data: dict) -> dict:
    """An operator Google account on Access: who, the scopes its login granted, and (`fix`, google.fix) the way to the
    ones it lacks: every scope SHAFT asks for, in one Data Access visit and one login."""
    from . import google
    granted = google.scopes({"scope": data.get("scope")})
    row = {"alias": alias, "address": data.get("address") or "",
           "scopes": [google.SCOPE_NAMES[s] for s in google.SCOPES if s in granted]}
    if missing := [s for s in google.SCOPES if s not in granted]:
        row["fix"] = google.fix(alias, data, missing[0]) | {"scope": ", ".join(google.SCOPE_NAMES[s] for s in missing)}
    return row


def telegram_status(name: str) -> dict:
    """{instance, token, bot, paired, account, service, problem, pairing}: whether `name` has a bot token (`bot`: its
    username, when Telegram told it), whether an account is paired with SHAFT's bots (one for all), who, whether the
    Telegram service runs (it has recorded itself, after asking Telegram about every bot), why not when a bot is there
    (`problem`, launchd's words), and whether a pairing code is out and not expired. Never a token or a code."""
    from datetime import datetime
    from . import autonomy, telegram
    from .version import service
    st = telegram.load()
    token = name in telegram.tokens()
    running = bool(service("telegram", stale=False))
    paired = st.get("paired") or {}
    pending = st.get("pairing") or {}
    try:
        open_code = bool(pending) and datetime.fromisoformat(pending["until"]) > datetime.now()
    except (KeyError, TypeError, ValueError):
        open_code = False
    return {"instance": name, "token": token, "bot": ((st.get("bots") or {}).get(name) or None) if token else None,
            "paired": bool(paired),
            "account": (paired.get("username") or str(paired.get("user_id", ""))) or None if paired else None,
            "service": running, "problem": autonomy.service_problem("telegram") if token and not running else None,
            "pairing": open_code}


def _granted(a: dict) -> list[str]:
    """Each grant of access() as a line for the instance."""
    lines = []
    for f in a["folders"]:
        lines.append(f"a folder of theirs, {'which you may also change' if f['write'] and not f.get('read_only_because') else 'read-only'}, which you see as "
                     f"shared/{f['label']}/ ({f['path']})")
    if a["browser"]["installed"] and a["browser"]["run"]:
        lines.append("a real browser (Chromium, with your own profile), from inside your `run` tool")
    if a["web_search"]:
        lines.append("web search (the web_search tool)")
    lines += [(f"their whole Gmail mailbox ({g['account']})" if g["all"] else f"their Gmail label {g['label']} "
               f"({g['account']})") + (", where you may find, read, create and change drafts for the operator to send"
                                     if g["draft"] else "")
              for g in a["mail"]]
    for alias in sorted({w["account"] for w in a.get("mail_watch", [])}):
        chosen = ", ".join(w["label"] for w in a.get("mail_watch", []) if w["account"] == alias)
        lines.append(f"the mail watch on {alias} tells you only about new mail under {chosen} (they chose these; "
                     "the rest of what you may read there you find with mail_search)")
    lines += [f"their calendar {g['name']} ({g['account']})" + (", which you may also write to" if g["write"] else "")
              for g in a["calendar"]]
    lines += [f"the Drive of {g['account']}: " + ("its own files and those shared with it" if g["reach"] == "all"
                                                  else "its own files") for g in a["drive"]]
    if docs := a.get("docs"):
        noun = "Doc" if len(docs) == 1 else "Docs"
        lines.append(f"permission to propose changes to {len(docs)} Google {noun}, which the operator applies")
    lines += [f"the Google Chat of {g['account']}" + (", where you may draft messages for them to send as themselves "
                                                      "(sent only when they ask)" if g.get("send") else "")
              for g in a["chat"]]
    for m in a["messengers"]:
        if m["all"] or m["chats"]:
            lines.append(f"their {m['name']}, read-only: " + ("every conversation" if m["all"] else
                                                              f"{len(m['chats'])} conversation(s) they chose"))
    if a.get("claude_notes"):
        lines.append("notes from their own Claude sessions in your inbox (Kind: claude): what they worked on with Claude, "
                     "written by Claude for you")
    if a["browser_tabs"]["on"]:
        lines.append("the tabs open in their own browser, which you may list and read"
                     + ("" if a["browser_tabs"]["alone"] else " when they write to you"))
    if a["browser_tabs"].get("act"):
        lines.append("their browser, where you may use browser_look, browser_act and account_new in conversation replies")
    if (a.get("screen") or {}).get("on"):
        lines.append("their Mac's screen: the window in front or the whole screen, which you may look at with "
                     "screen_look when they ask" + (" or while you work alone" if a["screen"]["alone"] else ""))
        if app := a["screen"].get("sharing"):
            lines.append(f"one window of their Mac, in {json.dumps(app, ensure_ascii=False)}, which they share with you now: "
                         "screen_look sees only that window, and screen_point outlines a text in it for them")
    granted_printers = [p["name"] for p in a.get("printers", []) if p.get("granted")]
    if granted_printers:
        lines.append(f"the operator's printers {', '.join(granted_printers)}: you may print a file of your folder on "
                     "them with print_file when they ask you to")
    ar = a.get("apple_reminders", {})
    if ar.get("all") or any(r["granted"] for r in ar.get("lists", [])):
        lines.append("their Apple Reminders lists: read with apple_reminders_read and change them when asked "
                     "with apple_reminders_add, apple_reminders_update and apple_reminders_delete")
    if (a.get("remarkable") or {}).get("on") and a["remarkable"].get("paired"):
        lines.append("their reMarkable tablet: send it a PDF with remarkable_send instead of printing when they ask, "
                     "read back what they wrote on it with remarkable_read, and keep it tidy (folders, newer versions in "
                     "place of older ones) with remarkable_move and remarkable_trash")
    if a["shortcuts"]:
        lines.append("their Shortcuts " + ", ".join(g["name"] for g in a["shortcuts"]) + ", which you may run on their "
                     "Mac with shortcut_run, as them")
    lists = a.get("apple_reminders") or {}
    asked = ["shortcut_run"] if a["shortcuts"] else []
    if lists.get("all") or any(r.get("granted") for r in lists.get("lists", [])):
        asked.append("apple_reminders_delete")
    if asked and a.get("ask_first", {}).get("on"):
        lines.append(" and ".join(asked) + ", each on a card the operator answers first: once they approve, call "
                     "action_approved with the request id")
    if a.get("ssh"):
        lines.append("SSH on their hosts " + ", ".join(g["label"] for g in a["ssh"]) + ", where you may run commands with "
                     "ssh_run" + (" (they approve each one on a card unless the host is set to run freely)"))
    if a.get("macs"):
        lines.append("commands on their other Macs " + ", ".join(m["name"] for m in a["macs"]) + " with mac_run (they approve "
                     "each one on a card unless that Mac is set to run freely)")
    if a["telegram"]:
        lines.append("a Telegram bot of your own, through which they can talk with you")
    return lines


def opening_text(name: str) -> str:
    """The setup's hidden opening, in English: the instance reads it as the first message of its conversation, and the
    operator sees only its reply."""
    from . import mac_commands, opconfig
    operator = core.instance_config(name).get("OPERATOR_NAME", "").strip()
    drive, _ = opconfig.drive(name)
    if drive is None:
        try:
            drive = (core.TEMPLATE / "drive.md").read_text()
        except OSError:
            drive = "(no drive.md: the default drive applies)"
    granted = _granted(access(name) | {"macs": mac_commands.granted(name)})
    who = (f"Your operator is {operator}. They have" if operator else "Your operator (they have not told you their name "
           "yet) has")
    reach = ("They have granted you:\n" + "\n".join(f"- {g}" for g in granted) if granted else
             "Nothing else is granted yet: only your own folder and tools.")
    return (f"This message comes from SHAFT's setup, not from your operator: they will not see it, only your reply.\n\n"
            f"{who} just created you, {name}, and set what you are for, in your drive.md:\n\n{drive.strip()}\n\n"
            f"{reach} They can grant more later from the app.\n\n"
            f"Please introduce yourself to them briefly — who you are and how you mean to help — and then ask two or "
            f"three questions to start.")

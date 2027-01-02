"""The web UI's Config, Drive and Access pages and their actions.

  Config  the instance's config.env, one field per key, saved through `shaft config` (opconfig.py): only that line
          changes, a value changed since the page was drawn is refused, a model switch sets its LLM_BASE_URL too.
  Drive   drive.md, shown and edited whole, saved through `shaft drive` after a diff.
  Access  what the operator grants it, each through its own CLI verb: supervisor tools, the cloud cap
          (shaft limits), jobs, the shared folders, mail labels, calendars, the battery; its secret *names*.

As everywhere in the web UI, an action runs the CLI subcommand (actions.py), so it inherits that command's checks
and refusals, and is logged as `web: operator …`. Secret values never pass through here.
"""
from __future__ import annotations

import difflib
import math
import secrets as _secrets
from datetime import datetime

from . import actions, screen, tabs, usage
from .core import SUP_DIR
from .web_actions import Refused, button, post_attrs
from .web_pages import Html, h, join

WHO = "web"
VERBS = ("config-set", "config-unset", "drive-set", "drive-remove", "limit", "jobs", "share", "mail", "calendar", "gdrive", "gdocs", "gchat", "messenger",
         "meetings", "shortcuts", "claude-notes", "reminders", "event-threads", "event-threads-quiet", "location", "printing", "remarkable", "apple-reminders", "tabs", "screen",
         "wake-on-messages", "tailnet", "battery-switch", "channel", "orders-add", "orders-drop", "account-delete")
DRIVE_MAX = 20000


def _ran(args: list[str], timeout: float = actions.RUN_NOW_S) -> tuple[int, str]:
    ok, last = actions.run_now(args, timeout, who=WHO)
    return (200, last) if ok else (409, last if last.startswith("refused") else f"refused: {last}")


def run(verb: str, name: str, form: dict) -> tuple[int, str]:
    """One M3 action for instance `name` (already checked): (HTTP status, what to tell the operator)."""
    if verb in ("config-set", "config-unset"):
        key = form.get("key", "").strip()
        if not key:
            raise Refused("which key?")
        args = (["config", name, "set", f"{key}={form.get('value', '')}"] if verb == "config-set"
                else ["config", name, "unset", key])
        if "saw" in form:                                   # what the page showed: refused if it changed since
            args += ["--expect", f"{key}={form['saw']}"] if form.get("saw_set") == "1" else ["--expect-unset", key]
        return _ran(args)
    if verb == "orders-add":
        from . import orders
        try:
            text = orders.clean(form.get("text", "").replace("\r\n", "\n"))
        except ValueError as e:
            raise Refused(str(e)) from None
        return _ran(["orders", name, "add", "--via", "web", "--", text])
    if verb == "orders-drop":
        oid = form.get("id", "").strip()
        if not oid:
            raise Refused("which order?")
        return _ran(["orders", name, "drop", "--via", "web", "--", oid])
    if verb == "drive-remove":
        return _ran(["drive", name, "remove", "--expect-sha", form.get("sha", "")])
    if verb == "drive-set":
        text = form.get("text", "")
        if not text.strip():
            raise Refused("an empty drive: use Remove instead (the default drive applies)")
        if len(text) > DRIVE_MAX:
            raise Refused(f"a drive is at most {DRIVE_MAX} characters ({len(text)})")
        tmp = SUP_DIR / "web" / f"drive-{_secrets.token_hex(6)}.md"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text.replace("\r\n", "\n"))
        try:
            return _ran(["drive", name, "set", "--file", str(tmp), "--expect-sha", form.get("sha", "")])
        finally:
            tmp.unlink(missing_ok=True)
    if verb == "limit":
        which, value = form.get("limit", ""), form.get("value", "").strip()
        if which != "cloud-cap" or not value:
            raise Refused(f"no limit {which!r} {value!r}")
        return _ran(["limits", name, which, value])
    if verb == "jobs":
        if form.get("op") not in ("on", "off"):
            raise Refused("jobs on or off?")
        return _ran(["jobs", name, form["op"]])
    if verb == "channel":
        value = form.get("value", "")
        if value not in ("auto", "web", "telegram"):
            raise Refused(f"no channel {value!r}: auto, web or telegram")
        return _ran(["channel", name, value])
    if verb == "share":
        folder = form.get("folder", "").strip()
        if not folder:
            raise Refused("which folder? (or Stop sharing)")
        if form.get("op") == "add":   # the Share form: a path, never the CLI's word for removing every folder
            if folder == "off":
                raise Refused("off is not a folder's path")
            return _ran(["share", name, folder])
        if form.get("op") in ("write", "read-only"):   # a folder already shared, by its path
            return _ran(["share", name, f"--{form['op']}", folder])
        if folder == "off":   # Stop sharing: one folder (which: its path), or every one
            return _ran(["share", name, "off", *([w] if (w := form.get("which", "").strip()) else [])])
        return _ran(["share", name, folder])
    if verb == "gdrive":
        op, alias = form.get("op", ""), form.get("alias", "").strip()
        if op == "off":
            return _ran(["gdrive", name, "off"])
        if op not in ("grant", "revoke") or not alias:
            raise Refused("gdrive grant or revoke needs an account")
        return _ran(["gdrive", name, op, alias] +
                    (["--all"] if op == "grant" and form.get("all") == "1" else []))
    if verb == "gdocs":
        from . import gdoc_edit, google
        op, alias = form.get("op", ""), form.get("alias", "").strip()
        if op not in ("grant", "revoke") or not google.ALIAS_RE.fullmatch(alias):
            raise Refused("Google Docs grant or revoke needs an account")
        try:
            file = gdoc_edit.parse_id(form.get("what", ""))
        except gdoc_edit.Refused as e:
            raise Refused(str(e)) from None
        return _ran(["gdocs", name, op, alias, file])
    if verb == "meetings":
        op, alias = form.get("op", ""), form.get("alias", "").strip()
        if "unfiled" in form:
            if form["unfiled"] != "1" or "alias" in form:
                raise Refused("Choose an account or unfiled meetings")
            alias = "--unfiled"
        elif not alias or alias.startswith("-"):
            raise Refused("Choose a meeting account")
        if op not in ("grant", "revoke"):
            raise Refused("Choose grant or revoke")
        return _ran(["meetings", op, name, alias])
    if verb == "shortcuts":
        op, which = form.get("op", ""), form.get("shortcut", "").strip()
        if op == "off":
            return _ran(["shortcuts", name, "off"])
        if op not in ("grant", "revoke") or not which:
            raise Refused("shortcuts grant or revoke needs a shortcut")
        return _ran(["shortcuts", name, op, which])
    if verb == "reminders":
        if form.get("op") not in ("on", "off"):
            raise Refused("reminders on or off?")
        return _ran(["reminders", name, form["op"]])
    if verb in ("event-threads", "event-threads-quiet"):
        if form.get("op") not in ("on", "off"):
            raise Refused("event threads on or off?")
        return _ran(["event-threads", name, *(["quiet"] if verb == "event-threads-quiet" else []), form["op"]])
    if verb == "wake-on-messages":
        if form.get("op") not in ("on", "off"):
            raise Refused("Wake on messages on or off?")
        return _ran(["wake-on-messages", name, form["op"]])
    if verb == "tabs":
        op, value = form.get("op"), form.get("value", "")
        if op in ("never", "allow"):
            try:
                value = tabs.hostname(value)
            except tabs.Refused as e:
                raise Refused(str(e)) from None
        elif not ((op in ("on", "off") and not value) or (op in ("alone", "act") and value in ("on", "off"))):
            raise Refused("Use on, off, alone on|off, act on|off, never <host> or allow <host>.")
        return _ran(["tabs", name, op, *([value] if value else [])])
    if verb == "screen":
        op, value = form.get("op"), form.get("value", "")
        if op in ("never", "allow"):
            try:
                value = screen.bundle_id(value)
            except screen.Refused as e:
                raise Refused(str(e)) from None
        elif not ((op in ("on", "off") and not value) or (op == "alone" and value in ("on", "off"))):
            raise Refused("Use on, off, alone on|off, never <bundle id> or allow <bundle id>.")
        return _ran(["screen", name, op, *([value] if value else [])])
    if verb == "location":
        if form.get("op") not in ("on", "off"):
            raise Refused("location on or off?")
        return _ran(["location", name, form["op"]])
    if verb == "remarkable":
        if form.get("op") not in ("on", "off"):
            raise Refused("reMarkable on or off?")
        return _ran(["remarkable", name, form["op"]])
    if verb == "apple-reminders":
        op, what = form.get("op"), form.get("what", "")
        if op in ("on", "off"):
            return _ran(["apple-reminders", name, op])
        if op in ("allow", "deny") and what:
            return _ran(["apple-reminders", name, op, "--id", "--", what])
        raise Refused("Choose all lists or a list id")
    if verb == "printing":
        op, what = form.get("op", ""), form.get("what", "").strip()
        if op in ("on", "off"):
            return _ran(["printing", name, op])
        if op not in ("allow", "deny") or not what:
            raise Refused("printing allow or deny needs a printer name")
        return _ran(["printing", name, op, what])
    if verb == "tailnet":
        op, what = form.get("op", ""), form.get("what", "").strip()
        if op == "off":
            return _ran(["tailnet", name, "off"])
        from . import tailnet
        try:
            tailnet.host_port(what)
        except ValueError as e:
            raise Refused(str(e)) from None
        if op not in ("grant", "revoke"):
            raise Refused("tailnet grant or revoke?")
        return _ran(["tailnet", name, op, what])
    if verb == "claude-notes":
        if form.get("op") not in ("on", "off"):
            raise Refused("notes from Claude on or off?")
        return _ran(["claude-notes", name, form["op"]])
    if verb == "gchat":
        for field in form:
            if field not in ("op", "alias", "name"):
                raise Refused(f"gchat does not accept field {field!r}")
        op, alias = form.get("op", ""), form.get("alias", "").strip()
        if op == "off":
            return _ran(["gchat", name, "off"])
        if op not in ("grant", "revoke", "grant-send", "revoke-send", "sign", "unsign") or not alias:
            raise Refused("gchat needs an account and a valid operation")
        return _ran(["gchat", name, op, alias])

    if verb == "messenger":
        op, app, chat = form.get("op", ""), form.get("app", ""), form.get("chat", "").strip()
        if op == "off":
            return _ran(["messenger", name, "off"])
        every = form.get("all") == "1"
        if op not in ("grant", "revoke") or app not in ("signal", "whatsapp") or every == bool(chat) or chat.startswith("-"):
            raise Refused("messenger grant or revoke needs an app, and one conversation or all of them")
        return _ran(["messenger", name, op, app] + (["--all"] if every else [_messenger_id(name, op, app, chat)]))

    if verb in ("mail", "calendar"):
        op = form.get("op", "")
        if op == "off":
            return _ran([verb, name, "off"])
        alias, what = form.get("alias", "").strip(), form.get("what", "").strip()
        if verb == "mail" and op in ("watch", "unwatch"):   # the labels its mail watch tells it about (core.mail_watch)
            if not alias or (op == "watch" and not what) or what == "*" or form.get("all"):
                raise Refused("mail watch needs an account and a label it reads (unwatch without one: every label)")
            return _ran([verb, name, op, alias, *([what] if what else [])])
        if verb == "mail":   # the whole mailbox is the ticked box (all=1), the reserved label "*" (supervisor/mail.ALL)
            if form.get("all", "") not in ("", "1") or what == "*":
                raise Refused("mail: the whole mailbox is the ticked box, not a label")
            if form.get("all") == "1":
                if what:
                    raise Refused("mail: either a label or the whole mailbox, not both")
                what = "*"
        allowed = (("grant", "revoke", "grant-write", "revoke-write") if verb == "calendar"
                   else ("grant", "revoke", "grant-draft", "revoke-draft"))
        if op not in allowed or not alias or not what:
            raise Refused(f"{verb} {op} needs an account and a {'label' if verb == 'mail' else 'calendar'}")
        if verb == "calendar" and op == "grant" and form.get("writable"):
            # The calendar this request names, resolved to its ID once (titles may hold commas or quotes): the read
            # grant and the write upgrade both name that ID, never one inferred from the stored grants, which another
            # request's grant may reorder in between. Both keep the CLI as the grant writer.
            from . import calendar, google
            try:
                cid = calendar.grant_id(alias, what)
            except (google.AccountError, google.ApiError) as e:
                raise Refused(f"not granted: {e}") from None
            status, text = _ran([verb, name, op, alias, cid])
            if status != 200:
                return status, text
            return _ran([verb, name, "grant-write", alias, cid])
        return _ran([verb, name, op, alias, what])
    if verb == "battery-switch":
        if form.get("op") not in ("on", "off"):
            raise Refused("battery on or off?")
        return _ran(["battery", form["op"], name])
    if verb == "account-delete":
        from . import core
        key = form.get("key", "")
        if not core.SECRET_NAME_RE.fullmatch(key):
            raise Refused("Give a valid account name.")
        try:
            deleted = core._delete_secret(core.instance_root(name), key, instance=False, account_only=True)
        except (core.KeyStoreUnreadable, core.UnsafePath, OSError):
            raise Refused("Cannot access the key store.") from None
        if not deleted:
            raise Refused("There is no account with that name.")
        core.log(f"web: operator deleted {name}'s account {key}")
        return 200, "Deleted the saved account."
    raise Refused(f"no action {verb!r}")


# -- config ----------------------------------------------------------------------------------------------------------
def _field_form(name: str, f: dict) -> Html:
    if f["secret"]:
        return h('<span class="dim">a secret: <code>shaft secret {n} …</code> in your terminal</span>', n=name)
    fields = {"name": name, "key": f["key"], "saw": f["value"] if f["set"] else "", "saw_set": "1" if f["set"] else "0"}
    hidden = join(h('<input type="hidden" name="{k}" value="{v}">', k=k, v=v) for k, v in fields.items())
    if f["choices"]:
        opts = list(f["choices"]) + ([f["value"]] if f["set"] and f["value"] not in f["choices"] else [])
        option = lambda o: h('<option value="{v}"{s}>{v}</option>', v=o, s=Html(" selected") if o == f["value"] else "")
        if f.get("groups"):             # LLM_MODEL: the models under their backend (Codex plan, Claude Code plan, …)
            groups: dict[str, list] = {}
            for o in opts:
                groups.setdefault(f["groups"].get(o, "Not offered any more"), []).append(o)
            body = join(h('<optgroup label="{g}">{o}</optgroup>', g=g, o=join(option(o) for o in os))
                        for g, os in groups.items())
        else:
            body = join(option(o) for o in opts)
        control = h('<select name="value" aria-label="{k} value">{o}</select>', k=f["key"], o=body)
    else:
        control = h('<input name="value" value="{v}" {num} maxlength="500" aria-label="{k} value">', v=f["value"],
                    k=f["key"], num=Html('inputmode="numeric" pattern="[0-9]+"') if f["numeric"] else "")
    extra = (Html(" It also sets LLM_BASE_URL to match.") if f["key"] == "LLM_MODEL" else "")
    save = h('<form class="cfg" data-post="/action/config-set" data-guard data-confirm="Set {k} for {n}? Only that line of its '
             'config.env changes; it takes effect from its next run.{x}"{a}>{hidden}{control}<button type="submit" '
             'class="small">Save</button></form>', k=f["key"], n=name, x=extra, hidden=hidden, control=control,
             a=post_attrs("Config", actions.RUN_NOW_S))
    unset = (button("config-unset", "Unset", f"remove {f['key']} from {name}'s config.env? "
                    + (f"The default ({f['default']}) applies." if f["default"] is not None else "Its code's default applies."),
                    {k: v for k, v in fields.items() if k != "value"}, cls="small") if f["set"] else Html(""))
    return join([save, unset])


def config_row(name: str, f: dict) -> Html:
    shown = f["value"] if f["set"] else h('<span class="dim">not set · default {d}</span>',
                                         d=f["default"] if f["default"] is not None else "from its code")
    return h('<tr data-row id="config-{k}"><td data-label="key"><code>{k}</code></td><td data-label="now">{v}</td>'
             '<td data-label="change">{form}</td><td data-label="what it is" class="dim help">{help}</td></tr>',
             k=f["key"], v=shown, form=_field_form(name, f), help=f["help"])


def config_page(name: str, fs: list[dict], history: list[str]) -> Html:
    rows = [config_row(name, f) for f in fs]
    table = h('<div class="tablewrap"><table class="config"><thead><tr><th>key</th><th>now</th><th>change</th>'
              '<th>what it is</th></tr></thead><tbody id="config-rows">{r}</tbody></table></div>', r=join(rows))
    add = h('<form class="cfg add" data-post="/action/config-set" data-add-row="#config-rows" data-reset="1" data-guard '
            'data-confirm="Add this key to {n}\'s '
            'config.env?"{a}><input type="hidden" name="name" value="{n}"><input name="key" placeholder="NEW_KEY" '
            'pattern="[A-Z][A-Z0-9_]*" required aria-label="key"><input name="value" placeholder="value" '
            'maxlength="500" aria-label="value"><input type="hidden" name="saw" value=""><input type="hidden" '
            'name="saw_set" value="0"><button type="submit" class="small">Add</button></form>', n=name,
            a=post_attrs("Config", actions.RUN_NOW_S))
    hist = (h('<ul class="lines">{li}</ul>', li=join(h("<li>{x}</li>", x=x) for x in history)) if history
            else Html('<p class="dim">no commits touch it yet</p>'))
    return join([h('<section class="panel"><h2>config.env</h2><p class="dim">Saved through <code>shaft config</code>: '
                   'only that line changes, and it is committed as yours (now if {n} is free, by its run otherwise). '
                   'A value that changed since this page was drawn is refused.</p>{t}<h3>Add a key</h3>{a}</section>',
                   n=name, t=table, a=add),
                 h('<section class="panel"><h2>Recent changes (git log of config.env: its own set_config lands '
                   'in its runs\' commits, yours in "changed from outside")</h2>{h}</section>', h=hist)])


# -- standing orders -------------------------------------------------------------------------------------------------
def orders_panel(name: str) -> Html:
    """The standing orders (orders.py) on the Config page: each in force with its Drop, the corrections its messages
    are still checked against, and a field to add one. Added and dropped through `shaft orders`."""
    from . import core, orders, superseded
    from .web_actions import button
    rows = [h('<li><b>{i}</b> {t} <span class="dim">· {by}, {at}{src}</span> {drop}</li>', i=o["id"], t=o["text"],
              by="yours" if o["by"] == "operator" else f"recorded by {name} from what you said",
              at=o["added_at"][:16].replace("T", " "), src=f" · {o['source']}" if o.get("source") else "",
              drop=button("orders-drop", "Drop", f"drop {name}'s standing order {o['id']}? It stops being shown to it "
                          "and its messages stop being checked against it.", {"name": name, "id": o["id"]},
                          cls="small")) for o in orders.listing(name)]
    dropped = [h('<li><b>{i}</b> {t} <span class="dim">· {at}, {by}{replaced}</span> {restore}</li>',
                 i=o["id"], t=o["text"], at=o["dropped_at"][:16].replace("T", " "),
                 by=f"dropped by {name} because you asked: «{o.get('asked', '')}»"
                 if o.get("dropped_by") == "instance" else "dropped by you",
                 replaced=f" · replaced by {o['replaced_by']}" if o.get("replaced_by") else "",
                 restore=button("orders-add", "Restore", f"restore order {o['id']} (as a new order)?",
                                {"name": name, "text": o["text"]}, cls="small"))
               for o in orders.recent_dropped(name)]
    held = [h('<li><b>{i}</b> {said} <span class="dim">· {n} of {need} messages passed</span></li>', i=c["id"],
              said=c["what_operator_said"], n=c["passes"], need=orders.CORRECTION_PASSES)
            for c in orders.corrections(name, core.INSTANCES / name)]
    past = [h('<li><b>{i}</b> {covers} <span class="dim">· {at}, because you wrote: «{words}»</span></li>', i=s["id"],
              covers=s["covers"], at=s["at"][:16].replace("T", " "), words=s["words"])
            for s in superseded.history(name)[:20]]
    add = h('<form class="act" data-post="/action/orders-add" data-reset="1" data-confirm="Add this standing order for '
            '{n}? It is shown to it verbatim in every run and conversation, and every message it sends you is checked '
            'against it."{a}><input type="hidden" name="name" value="{n}"><textarea name="text" rows="2" maxlength="{max}" '
            'required aria-label="standing order for {n}" placeholder="e.g. Retire the paper: do not ask again">'
            '</textarea><button type="submit" class="small">Add order</button></form>', n=name, max=orders.TEXT_MAX,
            a=post_attrs("Config", actions.RUN_NOW_S))
    return h('<section class="panel" data-row id="orders"><h2>Standing orders (shaft orders)</h2><p class="dim">'
             'Decisions that stay decided. {n} is shown each one verbatim in every run and conversation; a message it '
             'sends you that goes against one is refused by the judge with the order quoted. It can record an order it '
             'heard from you; it can drop or replace one when you ask in chat.</p>{list}{dropped}{held}{past}{add}</section>', n=name,
             list=h('<ul class="lines">{li}</ul>', li=join(rows)) if rows else h('<p class="dim">none</p>'),
             dropped=h('<details><summary>Dropped</summary>{rows}</details>',
                       rows=h('<ul class="lines">{li}</ul>', li=join(dropped)) if dropped else h('<p>none</p>')),
             held=h('<h3>Corrections still checked on its messages (each until {need} in a row pass)</h3>'
                    '<ul class="lines">{li}</ul>', need=orders.CORRECTION_PASSES, li=join(held)) if held else Html(""),
             past=h('<details><summary>Corrections your later words set aside</summary><ul class="lines">{li}</ul>'
                    '</details>', li=join(past)) if past else Html(""),
             add=add)


# -- drive -----------------------------------------------------------------------------------------------------------
def drive_diff(old: str | None, new: str) -> str:
    lines = list(difflib.unified_diff((old or "").splitlines(), new.replace("\r\n", "\n").rstrip("\n").splitlines(),
                                      "drive.md now", "drive.md after", lineterm=""))
    return "\n".join(lines) or "(no change)"


def drive_page(name: str, text: str | None, sha: str, rendered: Html) -> Html:
    current = (rendered if text is not None else
               h('<p class="dim">No drive.md: {n} has the drive every SHAFT instance starts with.</p>', n=name))
    # data-guard: leaving with an edit not saved asks first; data-keep: the text is kept in this browser until it is
    # saved, so a reload or an iOS back-swipe does not lose a long edit (W14, review 2026-10-24)
    edit = h('<form class="drive" data-post="/action/drive-set" data-diff="/preview/drive/{n}" data-guard '
             'data-keep="drive.{n}"{a}>'
             '<input type="hidden" name="name" value="{n}"><input type="hidden" name="sha" value="{sha}">'
             '<label>drive.md for {n}<textarea name="text" rows="14" maxlength="{max}" '
             'aria-label="drive.md for {n}">{t}</textarea></label><p class="dim" data-keep-note role="status"></p>'
             '<div class="actions" data-diff-ask><button type="submit">Show the diff and save</button></div>'
             '<div class="diffstep" data-diff-step hidden><pre class="diff" data-diff-out></pre>'
             '<p class="dim">Apply replaces {n}\'s drive.md. It reads it from its next run, and its journal says its '
             'purpose changed.</p>'
             '<div class="actions"><button type="submit" data-diff-apply>Apply</button>'
             '<button type="button" data-diff-back>Back</button></div></div></form>',
             n=name, sha=sha, t=text or "", max=DRIVE_MAX, a=post_attrs("Drive", actions.RUN_NOW_S))
    remove = (button("drive-remove", "Remove drive.md", f"remove {name}'s drive.md? The default drive applies from "
                     "its next run.", {"name": name, "sha": sha}, cls="small") if text is not None else Html(""))
    return h('<div data-row>{body}</div>', body=join([
                 h('<section class="panel"><h2>What {n} is for (drive.md, as it reads it)</h2>{c}</section>', n=name,
                   c=current),
                 h('<section class="panel"><h2>Change it</h2><p class="dim">Saved through <code>shaft drive</code>; '
                   'refused if drive.md changed since this page was drawn.</p>{e}{r}</section>', e=edit, r=remove)]))


# -- access ----------------------------------------------------------------------------------------------------------
WRITE_CONFIRM = ("Writes that tell nobody else happen at once; the rest wait for approval on /calendar/proposals.")


def google_accounts(name: str, accounts: dict) -> Html:
    """Show granted consent separately from instance grants: allowing writes cannot repair an old login. Never
    expose credentials; a missing web client gets its own setup instructions, never another project's client."""
    from . import core, google, web, web_google
    rows = []
    env = core.secrets_env() if accounts else {}
    for alias, data in accounts.items():
        client = (data.get("client") or alias).removesuffix(":web")
        missing = [google.LATER_SCOPES.get(scope, "")
                   + google.missing_scope_message(alias, data, scope) for scope in google.SCOPES
                   if scope not in google.scopes(data)]
        keys = google.client_keys(client + ":web")
        login = (h('<form method="get" action="/google/login"{a}><input type="hidden" name="alias" value="{alias}">'
                   '<input type="hidden" name="name" value="{n}"><button type="submit" class="small">Log in again</button>'
                   '</form>', alias=alias, n=name, a=post_attrs("Access", actions.RUN_NOW_S))
                 if all(env.get(k) for k in keys) else h('<p>{s}</p>', s=web_google.setup(client, web.url() + "/google/callback")))
        # The steps as buttons (google.fix): this client's project's Data Access page, the login command to copy.
        steps = (h('<p class="fixsteps"><a href="{u}" target="_blank" rel="noopener">Open Google Cloud (Data Access)</a> '
                   '<button type="button" class="small" data-copy-text="{c}">Copy command</button></p>',
                   u=google.console_url(client, env), c=google.login_command(alias, data)) if missing else "")
        rows.append(h('<li>{alias} · {address} · client {client} · granted {scopes} · since {since}'
                      '{missing}{steps}{login}</li>', alias=alias, address=data.get("address", "?"), client=data.get("client", "?"),
                      scopes=", ".join(sorted(google.scopes(data))) or "none", since=data.get("created", "?"),
                      missing=join(h('<p>{m}</p>', m=m) for m in missing), steps=steps, login=login))
    return h('<ul class="lines">{r}</ul>', r=join(rows))


def _mail_scope(label: str) -> dict:
    """A mail grant's fields in a form: its label, or all=1 for the whole mailbox."""
    return {"all": "1"} if label == "*" else {"what": label}


_USAGE_PERIODS = (("today", "Today"), ("week", "7 days"), ("month", "30 days"))
_USAGE_METRICS = (("tokens", "Tokens"), ("calls", "Calls"), ("cache", "Cache hit"), ("failures", "Failures"))


def _usage_bar(percent: float, color: str, pace: float | None = None) -> Html:
    tick = h('<line class="usage-pace" x1="{x}%" x2="{x}%" y1="0" y2="12"/>',
             x=pace) if pace is not None else Html("")
    return h('<svg class="usage-bar" height="12" aria-hidden="true">'
             '<rect class="usage-track" y="3" width="100%" height="6" rx="3"/>'
             '<rect class="{c}" y="3" width="{w}%" height="6" rx="3"/>{tick}</svg>',
             c=color, w=min(100, max(0, percent)), tick=tick)


def _usage_plan(a: dict, now: float) -> Html:
    pill = (h('<span class="usage-pill{active}">{label}</span>', active=" active" if a["in_use"] else "",
              label="In use" if a["in_use"] else "Not in use") if "in_use" in a else Html(""))
    plan = a["kind"] == "plan"
    parts = []
    if a.get("error"):
        parts.append(h('<p class="warn">{error}</p>', error=a["error"]))
    elif plan:
        for w in a["windows"]:
            used = w["used_percent"]
            pace = None if w["expired"] else w.get("elapsed_percent")
            color = ("usage-expired" if w["expired"] else "usage-danger" if used >= 90 else
                     "usage-warning" if used >= 70 else "usage-accent")
            ahead = pace is not None and used > pace + 10
            status = (h(' · <span class="{c}">{text}</span>', c="warn" if ahead else "",
                        text="Ahead of pace" if ahead else "On pace") if pace is not None else Html(""))
            parts.append(h('<div class="usage-window"><div class="usage-window-head"><span>{name}</span>'
                           '<b>{used}%</b></div>{bar}<p class="dim">{caption}{status}</p></div>',
                           name=w["name"].capitalize(), used=f"{used:g}", bar=_usage_bar(used, color, pace),
                           caption=usage.window_text(w, now), status=status))
        if a.get("note"):
            parts.append(h('<p class="dim">{note}</p>', note=a["note"]))
    else:
        limit = a.get("limit_usd")
        if limit is None:
            parts.append(Html('<p>No credit limit on this key.</p>'))
        else:
            left = a.get("remaining_usd")
            balance = f"{usage.dollars(left)} left of {usage.dollars(limit)}" if left is not None else (
                f"{usage.dollars(limit)} credit limit")
            used = a.get("used_usd")
            if used is None and left is not None:
                used = limit - left
            pct = 100 * used / limit if used is not None and limit > 0 else None
            color = "usage-danger" if pct is not None and pct >= 90 else (
                "usage-warning" if pct is not None and pct >= 70 else "usage-accent")
            parts.append(h('<p><b>{balance}</b>{reset}</p>{bar}', balance=balance,
                           reset=f" (resets {a['limit_reset']})" if a.get("limit_reset") else "",
                           bar=_usage_bar(pct, color) if pct is not None else Html("")))
        spent = [f"{usage.dollars(a[key])} {label}" for key, label in
                 (("used_today_usd", "today"), ("used_month_usd", "this month")) if a.get(key) is not None]
        if spent:
            parts.append(h('<p class="dim">Spent {spent}</p>', spent=" · ".join(spent)))
    as_of = a.get("as_of")
    stamp = datetime.fromtimestamp(as_of).strftime("As of %a %d %b %H:%M · ") if as_of is not None else ""
    return h('<section class="usage-card"><header class="usage-card-head"><h4>{name}</h4>{pill}</header>{body}'
             '<footer class="dim">{stamp}Shared by every instance on it.</footer></section>',
             name=a["provider"] + (" plan" if plan else " key"), pill=pill, body=join(parts), stamp=stamp)


def _usage_tokens(bucket: dict) -> int:
    return bucket["input_tokens"] + bucket["output_tokens"]


def _usage_cache(bucket: dict) -> float | None:
    return 100 * bucket["cached_tokens"] / bucket["input_tokens"] if bucket["input_tokens"] else None


def _pct(value: float | None) -> str:
    """62%, <1%, — : as the apps write a share (UsageDashboard.percent)."""
    if value is None:
        return "—"
    return "<1%" if 0 < value < 1 else f"{round(value)}%"


def _usage_kpis(p: dict) -> Html:
    failures = Html("")
    if p["errors"]:
        ratio = f" ({_pct(100 * p['errors'] / p['calls'])})" if p["calls"] else ""
        failures = h('<span class="bad">{n} failed{ratio}</span>', n=f"{p['errors']:,}", ratio=ratio)
    latency = (h('<span>avg {s} s</span>', s=f"{p['seconds'] / p['timed_calls']:.1f}")
               if p["timed_calls"] else Html(""))
    equivalent = ""
    # As the apps' Cost tile (UsageDashboard.cost) words it.
    if p["priced_calls"]:
        cost = usage.dollars(p["usd"])
        if p["plan_calls"]:
            equivalent = f"plus {p['plan_calls']:,} plan call{'s' * (p['plan_calls'] != 1)}"
    elif p["plan_calls"]:
        cost = "Plan"
        equivalent = (f"≈{usage.dollars(p['api_equivalent_usd'])} at API prices" if p["api_equivalent_calls"]
                      else "Not billed per call")
    elif p["unpriced_calls"]:
        cost = "No price"
        equivalent = f"{p['unpriced_calls']:,} unpriced calls"
    else:
        cost = "$0.00"
    cache = _usage_cache(p)
    tiles = (("Calls", f"{p['calls']:,}", join((failures, latency))),
             ("Tokens", usage.tokens(_usage_tokens(p)),
              f"{usage.tokens(p['input_tokens'])} in · {usage.tokens(p['output_tokens'])} out"),
             ("Cache hit", _pct(cache), f"{usage.tokens(p['cached_tokens'])} cached"),
             ("Cost", cost, equivalent))
    return join(h('<div class="usage-tile"><dt>{label}</dt><dd><b>{value}</b>'
                  '<div class="usage-tile-note dim">{note}</div></dd></div>',
                  label=label, value=value, note=note) for label, value, note in tiles)


def _usage_breakdown(p: dict, buckets: list[dict], slots: dict) -> Html:
    models = p["models"]
    if not models:
        names = {m["model"] for bucket in buckets for m in bucket["models"]}
        models = [{**p, "model": name} for name in sorted(names)] if len(names) == 1 else []
    other = {k: 0 for k in usage.COUNTS}
    rows = []
    for m in models:
        if m["model"] in slots:
            rows.append((m["model"], slots[m["model"]], m))
        else:
            for k in usage.COUNTS:
                other[k] += m[k]
    if len(rows) < len(models):
        rows.append(("Other", "usage-other", other))
    total = _usage_tokens(p)
    parts = []
    for name, color, m in rows:
        count = _usage_tokens(m)
        cache = _usage_cache(m)
        parts.append(h('<li><div class="usage-model-name"><svg width="10" height="10" aria-hidden="true">'
                       '<rect class="{c}" width="10" height="10" rx="2"/></svg><b>{name}</b></div>'
                       '{bar}<span class="dim">{calls} calls · {tokens} tokens · {cache} · {cost}</span></li>',
                       c=color, name=name, bar=_usage_bar(100 * count / total if total else 0, color),
                       calls=f"{m['calls']:,}", tokens=usage.tokens(count),
                       cache=f"{_pct(cache)} cached", cost=usage.cost(m)))
    return h('<ul class="usage-models">{rows}</ul>', rows=join(parts)) if parts else (
        Html('<p class="dim">No model usage in this period.</p>'))


SOURCE_NAMES = {"conversation": ("Conversations", "usage-src-conversation"),
                "autonomous": ("Autonomous runs", "usage-src-autonomous"),
                "unattributed": ("Not attributed", "usage-other")}


def _usage_sources(p: dict) -> Html:
    """The period split by whom the calls served (usage.py: sources), drawn as the by-model rows are."""
    sources = p.get("sources") or []
    total = _usage_tokens(p)
    parts = []
    for s in sources:
        name, color = SOURCE_NAMES[s["source"]]
        count = _usage_tokens(s)
        parts.append(h('<li><div class="usage-model-name"><svg width="10" height="10" aria-hidden="true">'
                       '<rect class="{c}" width="10" height="10" rx="2"/></svg><b>{name}</b></div>'
                       '{bar}<span class="dim">{calls} calls · {tokens} tokens · {cache} · {cost}</span></li>',
                       c=color, name=name, bar=_usage_bar(100 * count / total if total else 0, color),
                       calls=f"{s['calls']:,}", tokens=usage.tokens(count),
                       cache=f"{_pct(_usage_cache(s))} cached", cost=usage.cost(s)))
    if not parts:
        return Html('<p class="dim">No model usage in this period.</p>')
    note = (Html('<p class="dim usage-source-note">Not attributed: calls from before SHAFT recorded whom they served, '
                 'made when no run was recorded or while a conversation and a run overlapped.</p>')
            if any(s["source"] == "unattributed" for s in sources) else Html(""))
    return h('<ul class="usage-models">{rows}</ul>{note}', rows=join(parts), note=note)


def _nice_ceiling(top: float) -> int:
    """The axis top: the smallest of 2, 4, 5, 10 × 10^k at or over `top`, so its half is a round label too."""
    if top <= 2:
        return 2
    scale = 10 ** math.floor(math.log10(top))
    return int(next(scale * f for f in (1, 2, 4, 5, 10) if scale * f >= top))


def _usage_chart(buckets: list[dict], period: str, metric: str, label: str, slots: dict) -> Html:
    if not buckets:
        return Html('<p class="dim">No usage history in this period.</p>')
    hourly = period == "today"
    stride = {"today": 6, "week": 1, "month": 7}[period]
    measure = {"tokens": _usage_tokens, "calls": lambda b: b["calls"], "cache": _usage_cache,
               "failures": lambda b: b["errors"]}[metric]
    values = [measure(b) for b in buckets]
    top, base, left, right = 18, 152, 72, 590
    height = base - top
    step = (right - left) / len(buckets)
    ceiling = 100 if metric == "cache" else _nice_ceiling(max((v or 0) for v in values))
    parts = []
    for tick in (ceiling, ceiling // 2, 0):
        y = base - height * tick / ceiling
        text = f"{tick}%" if metric == "cache" else usage.tokens(tick)
        parts.append(h('<line class="usage-gridline" x1="{l}" x2="{r}" y1="{y}" y2="{y}"/>'
                       '<text x="{x}" y="{y}" text-anchor="end" dominant-baseline="middle">{label}</text>',
                       l=left, r=right, y=round(y, 2), x=left - 8, label=text))

    marks, path = [], []
    connected = False
    for i, (b, value) in enumerate(zip(buckets, values)):
        x = left + step * i
        center = x + step / 2
        stamp = b["hour"] + ":00" if hourly else b["date"]
        cache = _usage_cache(b)
        tip = (f"{stamp} · {b['calls']:,} calls · {b['input_tokens']:,} in · {b['output_tokens']:,} out · "
               f"{b['cached_tokens']:,} cached · {b['errors']:,} failed")
        if cache is not None:
            tip += f" · {_pct(cache)} cache hit"
        if i % stride == 0:
            axis_label = b["hour"][-2:] + ":00" if hourly else b["date"][5:]
            parts.append(h('<text x="{x}" y="180" text-anchor="middle">{label}</text>',
                           x=round(center, 2), label=axis_label))
        shapes = []
        if metric == "cache":
            if value is not None:
                y = base - height * min(100, max(0, value)) / 100
                path.append(f"{'L' if connected else 'M'}{center:.2f} {y}")
                shapes.append(h('<circle class="usage-accent" cx="{x}" cy="{y}" r="4">'
                                '<title>{tip}</title></circle>', x=round(center, 2), y=round(y, 2), tip=tip))
            connected = value is not None
        elif value:
            if metric == "failures":
                segments = {"usage-danger": value}
            else:
                segments = {}
                for model in b["models"]:
                    color = slots.get(model["model"], "usage-other")
                    segments[color] = segments.get(color, 0) + measure(model)
                segments = {color: n for color, n in sorted(segments.items()) if n > 0}
            if segments:
                bar_height = height * value / ceiling
                gap = min(2, bar_height / (2 * len(segments)))
                drawable = bar_height - gap * (len(segments) - 1)
                bottom, width = base, step * 0.72
                for index, (color, count) in enumerate(segments.items(), 1):
                    size = drawable * count / value
                    bx, by = center - width / 2, bottom - size
                    radius = min(4, width / 2, size) if index == len(segments) else 0
                    d = (f"M{bx:.2f} {bottom:.2f} V{by + radius:.2f} Q{bx:.2f} {by:.2f} {bx + radius:.2f} {by:.2f} "
                         f"H{bx + width - radius:.2f} Q{bx + width:.2f} {by:.2f} "
                         f"{bx + width:.2f} {by + radius:.2f} V{bottom:.2f} Z")
                    shapes.append(h('<path class="{c}" d="{d}"><title>{tip}</title></path>',
                                    c=color, d=d, tip=tip))
                    bottom = by - gap
        marks.append(h('<g><title>{tip}</title><rect class="usage-target" x="{x}" y="{y}" width="{w}" '
                       'height="{height}"/>{shapes}</g>',
                       tip=tip, x=round(x, 2), y=top - 4, w=round(step, 2), height=height + 8, shapes=join(shapes)))
    line = h('<path class="usage-cache-line" d="{d}"/>', d=" ".join(path)) if path else Html("")
    svg = h('<svg class="usage-plot" viewBox="0 0 600 190" role="img" aria-label="{label}">'
            '{axes}{line}{marks}</svg>', label=label, axes=join(parts), line=line, marks=join(marks))
    if metric not in ("tokens", "calls"):
        return svg
    # Two or more series: a legend, so a model is never told by its colour alone.
    shown = {slots.get(m["model"], "usage-other"): m["model"] for b in buckets for m in b["models"]}
    names = [(c, m) for m, c in slots.items() if c in shown] + (
        [("usage-other", "Other")] if "usage-other" in shown else [])
    if len(names) < 2:
        return svg
    return join([svg, h('<ul class="usage-legend">{items}</ul>', items=join(
        h('<li><svg width="10" height="10" aria-hidden="true"><rect class="{c}" width="10" height="10" rx="2"/></svg>'
          '{name}</li>', c=c, name=name) for c, name in names))])


def _usage_radios(uid: str, group: str, options: tuple, default: str) -> tuple[Html, Html]:
    inputs, labels = [], []
    for key, label in options:
        id_ = f"{uid}-{group}-{key}"
        inputs.append(h('<input class="usage-radio usage-{group}-{key}" type="radio" name="{uid}-{group}" '
                        'id="{id}" aria-label="{label}"{checked}>', group=group, key=key, uid=uid, id=id_, label=label,
                        checked=Html(" checked") if key == default else Html("")))
        labels.append(h('<label class="usage-label-{group}-{key}" for="{id}">{label}</label>',
                        group=group, key=key, id=id_, label=label))
    return join(inputs), join(labels)


def usage_panel(u: dict) -> Html:
    """The Access page's usage dashboard, rendered from usage.summary."""
    allowances = u.get("allowances") or ([u["allowance"]] if u.get("allowance") else [])
    now = datetime.fromisoformat(u["generated_at"]).timestamp() if u.get("generated_at") else datetime.now().timestamp()
    plans = join(_usage_plan(a, now) for a in allowances) if allowances else (
        Html('<p class="dim">This provider reports no allowance to SHAFT.</p>'))
    daily = u["daily"]
    totals = {}
    for day in daily:
        for m in day["models"]:
            totals[m["model"]] = totals.get(m["model"], 0) + _usage_tokens(m)
    order = sorted(totals, key=lambda model: (-totals[model], model))
    slots = {m: f"usage-s{i}" for i, m in enumerate(order[:4], 1)}

    uid = f"usage-{_secrets.token_hex(6)}"
    period_inputs, period_labels = _usage_radios(uid, "period", _USAGE_PERIODS, "week")
    metric_inputs, metric_labels = _usage_radios(uid, "metric", _USAGE_METRICS, "tokens")
    kpis, charts, breakdowns, by_source = [], [], [], []
    for (period, label), p, series in zip(_USAGE_PERIODS, u["periods"], (u["hourly"], daily[-7:], daily)):
        kpis.append(h('<dl class="usage-kpis usage-show-{p}">{tiles}</dl>', p=period, tiles=_usage_kpis(p)))
        charts.append(h('<div class="usage-charts usage-show-{p}">{charts}</div>', p=period, charts=join(
            h('<div class="usage-chart usage-show-{metric}">{svg}</div>', metric=metric,
              svg=_usage_chart(series, period, metric, f"{title} · {label}", slots))
            for metric, title in _USAGE_METRICS)))
        breakdowns.append(h('<div class="usage-breakdown usage-show-{p}">{rows}</div>', p=period,
                            rows=_usage_breakdown(p, daily[-p["days"]:], slots)))
        by_source.append(h('<div class="usage-breakdown usage-show-{p}">{rows}</div>', p=period,
                           rows=_usage_sources(p)))
    unreadable = (h('<p class="warn">Unreadable ledger rows omitted: {n}.</p>', n=f"{u['unreadable_rows']:,}")
                  if u.get("unreadable_rows") else Html(""))
    return h('<div class="usage-panel"><p class="dim">Model now: <b>{model}</b></p>'
             '<h3>Plans</h3><div class="usage-plans">{plans}</div>'
             '<div class="usage-dashboard">{period_inputs}<header class="usage-heading"><h3>Usage</h3>'
             '<div class="usage-tabs" role="group" aria-label="Period">{period_labels}</div></header>{kpis}'
             '{metric_inputs}<div class="usage-chart-card"><div class="usage-tabs" role="group" aria-label="Metric">'
             '{metric_labels}</div>{charts}</div><h3>By source</h3>{by_source}<h3>By model</h3>{breakdowns}</div>'
             '<footer class="usage-notes">{unreadable}<p class="dim">This instance’s own calls through the broker.'
             '</p></footer></div>', model=u.get("model") or "not set", plans=plans, period_inputs=period_inputs, period_labels=period_labels,
             metric_inputs=metric_inputs, metric_labels=metric_labels, kpis=join(kpis), charts=join(charts),
             breakdowns=join(breakdowns), by_source=join(by_source), unreadable=unreadable)


_GOOGLE_GRANTS = {"mail": "Mail", "calendar": "Calendar", "gdrive": "Drive",
                  "docs": "Google Docs it may propose changes to",
                  "gchat": "Google Chat", "meetings": "Meetings"}


def _account_grants(alias: str, a: dict, kind: str) -> list[dict]:
    return [g for g in a.get(kind, []) if g["account"] == alias]


def account_summary(alias: str, a: dict) -> str:
    """Summarize the instance's grants for one Google account."""
    parts = []
    mail = _account_grants(alias, a, "mail")
    if mail:
        labels = "label" if len(mail) == 1 else "labels"
        scope = "Whole mailbox" if any(g["label"] == "*" for g in mail) else f"Mail: {len(mail)} {labels}"
        parts.append(scope + (" + drafts" if any(g.get("draft") for g in mail) else ""))
    calendars = _account_grants(alias, a, "calendar")
    if calendars:
        noun = "calendar" if len(calendars) == 1 else "calendars"
        writable = " (can change events)" if any(g.get("write") for g in calendars) else ""
        parts.append(f"{len(calendars)} {noun}{writable}")
    drive = _account_grants(alias, a, "gdrive")
    if drive:
        parts.append("Drive: also shared files" if any(g["reach"] == "all" for g in drive) else "Drive: its own files")
    if docs := _account_grants(alias, a, "docs"):
        parts.append(f"{len(docs)} Google {'Doc' if len(docs) == 1 else 'Docs'}")
    if _account_grants(alias, a, "gchat"):
        parts.append("Google Chat")
    if _account_grants(alias, a, "meetings"):
        parts.append("Meetings")
    return " · ".join(parts) or "Nothing granted"


def _grant_block(id: str, title: str, body: Html) -> Html:
    return h('<div class="grant-block" data-row id="{id}"><h3>{title}</h3>{body}</div>',
             id=id, title=title, body=body)


def _grant_list(rows: list[Html]) -> Html:
    return h('<ul class="lines">{r}</ul>', r=join(rows)) if rows else h('<p class="dim">none</p>')


def _scoped_access(n: str, kind: str, items: list[dict], account_field: Html) -> Html:
    what_key, what_label = ("label", "label") if kind == "mail" else ("calendar", "name")
    rows = [h('<li>{acct}/{label} {w} {b}</li>', acct=g["account"],
              label="(whole mailbox)" if kind == "mail" and g[what_label] == "*" else g[what_label],
              w=(join([h('<span>{s}</span>', s="writable" if g.get("write") else "read only"),
                       button("calendar", "Read only" if g.get("write") else "Allow writing",
                              (f"Make {n}'s calendar {g['account']}/{g['name']} read only? " if g.get("write")
                               else f"Allow {n} to write to {g['account']}/{g['name']}? ") + WRITE_CONFIRM,
                              {"name": n, "op": "revoke-write" if g.get("write") else "grant-write",
                               "alias": g["account"], "what": g["calendar"]}, cls="small")])
                 if kind == "calendar" else join([
                     h('<span>{s}</span>', s="drafts" if g.get("draft") else "read only"),
                     button("mail", "Read only" if g.get("draft") else "Allow drafts",
                            (f"Make {n}'s mail {g['account']}/{g['label']} read only?"
                             if g.get("draft") else
                             f"Allow {n} to find, read, create and change drafts for {g['account']}/{g['label']}? "
                             "This never allows sending."),
                            {"name": n, "op": "revoke-draft" if g.get("draft") else "grant-draft",
                             "alias": g["account"], **_mail_scope(g["label"])}, cls="small")])),
              b=button(kind, "Revoke", f"revoke {n}'s {kind} grant {g['account']}/{g[what_label]}? From its next "
                       f"{kind} call.", {"name": n, "op": "revoke", "alias": g["account"],
                                         **(_mail_scope(g[what_key]) if kind == "mail" else {"what": g[what_key]})},
                       cls="small")) for g in items]
    grant = h('<form class="act" data-post="/action/{k}" data-confirm="Let {n} read this {thing}? The check is '
              'made by the CLI. {confirm}"{a}><input type="hidden" name="name" value="{n}"><input type="hidden" name="op" '
              'value="grant">{account}<input name="what" '
              'placeholder="{ph}" aria-label="{thing}"{req}>{writable}<button type="submit" class="small">Grant</button>'
              '</form>', k=kind, n=n, account=account_field, thing="label" if kind == "mail" else "calendar",
              req=Html("") if kind == "mail" else Html(" required"),
              ph="label" if kind == "mail" else "primary, a title or an ID",
              confirm=WRITE_CONFIRM if kind == "calendar" else "With whole mailbox ticked it reads every thread.",
              writable=Html('<label><input type="checkbox" name="writable" value="1">writable</label>')
                       if kind == "calendar" else Html('<label><input type="checkbox" name="all" value="1">whole '
                                                       'mailbox (no label: every thread but drafts, trash and '
                                                       'spam)</label>'),
              a=post_attrs("Access", actions.RUN_NOW_S))
    return _grant_list(rows) + grant


def _mail_watch_access(n: str, alias: str, a: dict, account_field: Html) -> Html:
    """The labels the mail watch tells it about on this account: every label it reads, or those chosen here."""
    chosen = [w["label"] for w in a.get("mail_watch", []) if w["account"] == alias]
    rows = [h('<li>{label} {b}</li>', label=label,
              b=button("mail", "Stop watching", f"Stop telling {n} about new mail under {alias}/{label}?" + (
                  f" It is the last one chosen: {n} will be told about every label it reads on {alias} again."
                  if len(chosen) == 1 else ""),
                       {"name": n, "op": "unwatch", "alias": alias, "what": label}, cls="small")) for label in chosen]
    every = button("mail", "Watch every label", f"Tell {n} about new mail under every label it reads on {alias}?",
                   {"name": n, "op": "unwatch", "alias": alias}, cls="small") if chosen else Html("")
    add = h('<form class="act" data-post="/action/mail"{a}><input type="hidden" name="name" value="{n}">'
            '<input type="hidden" name="op" value="watch">{account}<input name="what" placeholder="label" '
            'aria-label="label to watch" required><button type="submit" class="small">Watch</button></form>',
            n=n, account=account_field, a=post_attrs("Access", actions.RUN_NOW_S))
    said = (h('<p class="dim">Watch (WATCH_MAIL): new mail under these labels only.</p>') if chosen else
            h('<p class="dim">Watch (WATCH_MAIL): new mail under every label it reads. Name labels to watch only '
              'those.</p>'))
    return join([said, _grant_list(rows) if chosen else Html(""), every, add])


def _docs_access(n: str, alias: str, data: dict | None, items: list[dict], account_field: Html) -> Html:
    from . import core, google, web, web_google
    rows = [h('<li><a href="https://docs.google.com/document/d/{file}/edit" target="_blank" rel="noopener">'
              '{title}</a> {remove}</li>', file=g["file"], title=g["name"],
              remove=button("gdocs", "Remove", f"Remove this Google Docs grant for {n}?",
                            {"name": n, "op": "revoke", "alias": alias, "what": g["file"]}, cls="small"))
            for g in items]
    body = h('<p class="dim">Each change appears on a card, and only Apply writes it. Google lets SHAFT edit only '
             'the documents chosen in its picker.</p>') + _grant_list(rows)
    if not data:
        return body
    client = (data.get("client") or alias).removesuffix(":web")
    env = core.secrets_env()
    web_client = all(env.get(k) for k in google.client_keys(client + ":web"))
    if not web_client:
        body += h('<p>{s} You can also use the Mac app or <code>shaft gdocs {n} pick {alias}</code>.</p>',
                  s=web_google.setup(client, web.url() + "/google/callback"), n=n, alias=alias)
    if google.DRIVE_FILE not in google.scopes(data):
        return body + h('<p>{s}</p>', s=google.missing_scope_message(alias, data, google.DRIVE_FILE))
    if web_client:
        body += h('<form method="get" action="/google/documents">{account}<input type="hidden" name="name" value="{n}">'
                  '<button type="submit" class="small">Choose documents</button></form>', account=account_field, n=n)
    return body + h('<form class="act" data-post="/action/gdocs"{a}><input type="hidden" name="name" value="{n}">'
                    '<input type="hidden" name="op" value="grant">{account}<input name="what" '
                    'placeholder="Google Docs link or ID" aria-label="Google Docs link or ID" required>'
                    '<button type="submit" class="small">Add document</button></form>',
                    a=post_attrs("Access", actions.RUN_NOW_S), n=n, account=account_field)


def _google_grant_block(n: str, a: dict, kind: str, alias: str) -> Html:
    items = _account_grants(alias, a, kind)
    account_field = h('<input type="hidden" name="alias" value="{alias}">', alias=alias)
    block_id, title = f"access-{kind}-{alias}", _GOOGLE_GRANTS[kind]
    if kind == "mail":
        return _grant_block(block_id, title, _scoped_access(n, kind, items, account_field)
                            + _mail_watch_access(n, alias, a, account_field) if items else
                            _scoped_access(n, kind, items, account_field))
    if kind == "calendar":
        return _grant_block(block_id, title, _scoped_access(n, kind, items, account_field))
    if kind == "docs":
        return _grant_block(block_id, title, _docs_access(n, alias, a.get("google_accounts", {}).get(alias),
                                                        items, account_field))
    if kind == "gdrive":
        rows = [h('<li>{alias} ({reach}) {b}</li>', alias=g["account"], reach=g["reach"],
                  b=button("gdrive", "Revoke", f"revoke {n}'s Drive grant {g['account']} and delete its copies?",
                           {"name": n, "op": "revoke", "alias": g["account"]}, cls="small")) for g in items]
        grant = h('<form class="act" data-post="/action/gdrive" data-confirm="Let {n} read this Google Drive account? '
                  'If everything is ticked, files shared by strangers also reach the instance."{a}>'
                  '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                  '{account}<label><input type="checkbox" name="all" value="1">everything, including files shared '
                  'from outside</label><button type="submit" class="small">Grant</button></form>',
                  n=n, account=account_field, a=post_attrs("Access", actions.RUN_NOW_S))
    elif kind == "gchat":
        rows = [h('<li>{alias}{send} {s} {sign} {b}</li>', alias=g["account"],
                  send=" (+ drafts it sends when you ask)" if g.get("send") else "",
                  s=button("gchat", "Stop drafts" if g.get("send") else "Allow drafts",
                           (f"Stop {n} from sending Chat drafts as you on {g['account']}? Reading stays."
                            if g.get("send") else
                            f"Let {n} write Google Chat drafts on {g['account']} that are sent as you only when you "
                            "press Send on their card or ask it to send them?"),
                           {"name": n, "op": "revoke-send" if g.get("send") else "grant-send", "alias": g["account"]},
                           cls="small"),
                  sign=button("gchat", "Stop signing" if g.get("signed") else "Sign its Chat messages",
                              f"Change signing of {n}'s Chat messages on {g['account']}?",
                              {"name": n, "op": "unsign" if g.get("signed") else "sign", "alias": g["account"]},
                              cls="small") if g.get("send") else "",
                  b=button("gchat", "Revoke", f"revoke {n}'s Chat grant {g['account']} and delete its copies?",
                           {"name": n, "op": "revoke", "alias": g["account"]}, cls="small")) for g in items]
        grant = h('<form class="act" data-post="/action/gchat" data-confirm="Let {n} read every Google Chat conversation '
                  'on this account? Downloads are deleted on revoke."{a}>'
                  '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                  '{account}<button type="submit" class="small">Grant</button></form>',
                  n=n, account=account_field, a=post_attrs("Access", actions.RUN_NOW_S))
    else:
        rows = [h('<li>{alias} {b}</li>', alias=g["account"],
                  b=button("meetings", "Revoke", f"Revoke the meeting grant for {g['account']}?",
                           {"name": n, "op": "revoke", "alias": g["account"]}, cls="small")) for g in items]
        grant = h('<form class="act" data-post="/action/meetings" '
                  'data-confirm="Let {n} read transcripts filed under this account?"{a}>'
                  '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                  '{account}<button type="submit" class="small">Grant</button></form>',
                  n=n, account=account_field, a=post_attrs("Access", actions.RUN_NOW_S))
    return _grant_block(block_id, title, _grant_list(rows) + grant)


def _account_summary_line(alias: str, a: dict) -> Html:
    return h('<p class="dim" id="access-summary-{alias}">{summary}</p>', alias=alias, summary=account_summary(alias, a))


def _google_access(name: str, a: dict) -> Html:
    # An account logged out since keeps its grants (the CLI still lists and revokes them): its panel stays, so they
    # remain visible and revocable here.
    held = {g["account"] for kind in _GOOGLE_GRANTS for g in a.get(kind, []) if g["account"] is not None}
    aliases = sorted(set(a["accounts"]) | held)
    if not aliases:
        return h('<section class="panel"><h2>Google accounts</h2><p class="dim">No Google account logged in: '
                 '<code>shaft google login …</code> in your terminal.</p></section>')
    panels = []
    for alias in aliases:
        data = a.get("google_accounts", {}).get(alias)
        signin = (google_accounts(name, {alias: data}) if data is not None else
                  h('<p class="dim">Not logged in: <code>shaft google login {alias} …</code> in your terminal.</p>',
                    alias=alias))
        panels.append(h('<section class="panel" id="access-google-{alias}"><h2>{alias} '
                        '<span class="dim">{address}</span></h2>{summary}{grants}{signin}</section>',
                        alias=alias, address=(data or {}).get("address") or "not logged in",
                        summary=_account_summary_line(alias, a),
                        grants=join(_google_grant_block(name, a, kind, alias) for kind in _GOOGLE_GRANTS),
                        signin=_grant_block(f"access-sign-in-{alias}", "Sign-in", signin)))
    return join(panels)


def access_page(name: str, a: dict, row: str = "", alias: str | None = None) -> Html:
    from .web_actions import tool_switches
    if row == "gdocs":
        row = "docs"
    if alias and row in _GOOGLE_GRANTS:
        return _google_grant_block(name, a, row, alias) + _account_summary_line(alias, a)
    n = name
    cap = h('<div data-row><div class="kv">'
        '<div class="row"><span class="label">cloud cap</span><span>${cap} a day {capd} · spent today ${spent}</span>'
        '</div></div><div class="actions">'
        '<form class="act" data-post="/action/limit" data-confirm="Set {n}\'s daily cloud cap? Its cloud calls stop '
        'for the day once it is spent."{a}><input type="hidden" name="name" value="{n}"><input type="hidden" '
        'name="limit" value="cloud-cap"><input name="value" inputmode="decimal" placeholder="dollars" '
        'aria-label="cloud cap in dollars" required><button type="submit" class="small">Set cloud cap</button></form>'
        '{capoff}</div></div>', n=n,
        cap=f"{a['cloud_cap']:.2f}", capd="(yours)" if a["cloud_cap_own"] else "(default)",
        spent=f"{a['spent_today']:.2f}",
        capoff=button("limit", "Default cap", f"put {n}'s cloud cap back to the default (${a['cloud_cap_default']:.2f})?",
                      {"name": n, "limit": "cloud-cap", "value": "off"}, "" if a["cloud_cap_own"] else "already the default",
                      cls="small"),
        a=post_attrs("Access", actions.RUN_NOW_S))
    jobs_op = "on" if a["jobs_off"] else "off"
    jobs = join([h('<p>Jobs are <b>{s}</b>.</p>', s="off" if a["jobs_off"] else "on"),
                 button("jobs", f"Switch jobs {jobs_op}", f"switch {n}'s scheduled jobs {jobs_op}?",
                        {"name": n, "op": jobs_op}, cls="small"),
                 h('<pre>{t}</pre>', t=a["jobs_text"])])
    folders = [h('<li>{p} <span class="dim">as shared/{l}/ ({m})</span> {mode} {stop}{why}</li>', p=f["path"], l=f["label"],
                 m="read-only for now" if f.get("read_only_because") else "read and write" if f.get("write") else "read-only",
                 why=h('<p class="dim">{w}.</p>', w=f["read_only_because"]) if f.get("read_only_because") else Html(""),
                 mode=button("share", "Make read-only" if f.get("write") else "Allow changes",
                             f"let {n} only read {f['path']}, from its next run?" if f.get("write") else
                             f"let {n} change, add and delete files in {f['path']}, from its next run?",
                             {"name": n, "op": "read-only" if f.get("write") else "write", "folder": f["path"]}, cls="small"),
                 stop=button("share", "Stop sharing", f"stop sharing {f['path']} with {n}?",
                             {"name": n, "folder": "off", "which": f["path"]}, cls="small"))
               for f in a["shared"]]
    share = join([h('<p>{s}</p>', s=f"{n} may read these folders, from its next run:" if folders
                    else f"{n} has no shared folder"),
                  h('<ul>{li}</ul>', li=join(folders)) if folders else Html(""),
                  h('<form class="act" data-post="/action/share" data-confirm="Let {n} read this folder too (as shared/<its name>/), '
                    'from its next run? A new folder is read-only; one already shared keeps its access."{a}><input type="hidden" name="name" value="{n}">'
                    '<input type="hidden" name="op" value="add"><input name="folder" placeholder="/Users/…/a folder" aria-label="folder" required size="40">'
                    '<button type="submit" class="small">Share</button></form>', n=n,
                    a=post_attrs("Access", actions.RUN_NOW_S)),
                  button("share", "Stop sharing all", f"stop sharing every folder with {n}?",
                         {"name": n, "folder": "off"}, cls="small") if len(folders) > 1 else Html("")])
    shortcut_rows = [h('<li>{s}{gone} {b}</li>', s=g["name"],
                       gone=" (no longer on this Mac)" if g["present"] is False else "",
                       b=button("shortcuts", "Revoke", f"Stop {n} running the shortcut {g['name']}?",
                                {"name": n, "op": "revoke", "shortcut": g["id"]}, cls="small"))
                     for g in a.get("shortcuts", [])]
    offer = [r for r in a.get("shortcuts_available", []) if r["id"] not in {g["id"] for g in a.get("shortcuts", [])}]
    shortcut_grant = (h('<form class="act" data-post="/action/shortcuts" data-confirm="Let {n} run this shortcut on '
                        'your Mac, as you? It can do whatever the shortcut does."{a}>'
                        '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                        '<select name="shortcut" aria-label="shortcut">{o}</select>'
                        '<button type="submit" class="small">Grant</button></form>', n=n,
                        o=join(h('<option value="{i}">{t}</option>', i=r["id"], t=r["name"]) for r in offer),
                        a=post_attrs("Access", actions.RUN_NOW_S)) if offer else
                      h('<p class="dim">{t}</p>', t=a.get("shortcuts_problem") or "No other shortcut on this Mac."))
    shortcut_access = join([h('<ul class="lines">{r}</ul>', r=join(shortcut_rows)) if shortcut_rows else
                            h('<p class="dim">none</p>'), shortcut_grant,
                            h('<p class="dim">A shortcut runs on this Mac as you, with your apps and accounts, when '
                              '{n} calls it (shortcut_run): grant only the ones whose effects you accept.</p>', n=n)])

    notes_on = a.get("claude_notes", False)
    claude_access = join([
        h('<p>Notes from your Claude sessions (Claude Desktop, Claude Code, through <code>shaft mcp</code>): <b>{s}</b>. '
          'A note lands in its inbox and is read at its next wake; it never wakes it.</p>', s="on" if notes_on else "off"),
        button("claude-notes", "Turn off" if notes_on else "Turn on",
               f"{'Stop' if notes_on else 'Let'} your Claude sessions {'leaving' if notes_on else 'leave'} notes in {n}'s inbox?",
               {"name": n, "op": "off" if notes_on else "on"}, cls="small")])

    reminders_on = a.get("reminders", False)
    reminder_access = join([
        h('<p>Reminders: <b>{s}</b>. When on, {n} may set reminders that show in your Reminders and fall due as a note '
          'in its inbox that wakes it. Every new reminder notifies your devices: reminders are for you to do or be '
          'told something, never its own follow-ups. Switched off, the reminders it set still fall due and stay yours '
          'to finish.</p>', s="on" if reminders_on else "off", n=n),
        button("reminders", "Turn off" if reminders_on else "Turn on",
               f"{'Stop' if reminders_on else 'Let'} {n} {'setting' if reminders_on else 'set'} reminders?",
               {"name": n, "op": "off" if reminders_on else "on"}, cls="small")])

    events_on = a.get("event_threads", False)
    quiet_on = a.get("event_threads_quiet", False)
    event_access = join([
        h('<p>Event threads: <b>{s}</b>. When on, each relevant event on the calendars granted to {n} (timed, not '
          'declined, with someone else invited) opens as a thread in your sidebar a day ahead, which {n} prepares with '
          'what you need for it; the thread of an event you never wrote in closes after it.{g}</p>',
          s="on" if events_on else "off", n=n,
          g="" if a["calendar"] else " No calendar is granted to it yet, so none opens."),
        button("event-threads", "Turn off" if events_on else "Turn on",
               f"{'Stop opening' if events_on else 'Open'} threads for {n}'s calendar events?",
               {"name": n, "op": "off" if events_on else "on"}, cls="small")])
    if events_on:
        event_access = join([
            event_access,
            h("<p>Only when there's something to add: <b>{s}</b>. "
              "An event's thread appears once the instance has written something in it.</p>",
              s="on" if quiet_on else "off"),
            button("event-threads-quiet", "Turn off" if quiet_on else "Turn on", "",
                   {"name": n, "op": "off" if quiet_on else "on"}, cls="small")])
    from .autonomy import MESSAGE_WAKE_MIN, MESSAGE_WAKES_PER_DAY
    message_wakes_on = a.get("wake_on_messages", False)
    message_wake_access = join([
        h('<p><b>{s}</b>. Applies only when the wake interval is 0. Messages from your other instances can wake '
          '{n} at most once every {minutes} minutes and {cap} times per server-local day.</p>',
          s="On" if message_wakes_on else "Off", n=n, minutes=MESSAGE_WAKE_MIN, cap=MESSAGE_WAKES_PER_DAY),
        button("wake-on-messages", "Turn off" if message_wakes_on else "Turn on", "",
               {"name": n, "op": "off" if message_wakes_on else "on"}, cls="small")])
    location_on = a.get("location", False)
    location_access = join([
        h('<p>Your location: <b>{s}</b>. When on, {n} sees where you are as the SHAFT iPhone app shares it (the places '
          'you arrive at and leave, and larger moves; iPhone app: Settings › Location), in every prompt as context. '
          'It never sees it while this is off.</p>', s="on" if location_on else "off", n=n),
        button("location", "Turn off" if location_on else "Turn on",
               f"{'Stop' if location_on else 'Let'} {n} {'seeing' if location_on else 'see'} where you are?",
               {"name": n, "op": "off" if location_on else "on"}, cls="small")])
    rm = a.get("remarkable") or {}
    rm_on = bool(rm.get("on"))
    remarkable_access = join([
        h('<p>Your reMarkable: <b>{s}</b>. When on, {n} sends documents to your tablet\'s home instead of printing them '
          '(<code>remarkable_send</code>), reads back what you wrote and highlighted on them '
          '(<code>remarkable_read</code>), and can move, rename and delete what is on it (<code>remarkable_move</code>, '
          '<code>remarkable_trash</code>: deleted documents go to the tablet\'s trash), through reMarkable\'s cloud.</p>', s="on" if rm_on else "off", n=n),
        h('<p class="warn">The tablet is not paired with SHAFT: pair it in the SHAFT app on this Mac (Settings → '
          'reMarkable) or run <code>shaft remarkable pair</code> here, with a one-time code from {u}.</p>',
          u=rm.get("connect_url") or "my.remarkable.com") if not rm.get("paired") else Html(""),
        button("remarkable", "Turn off" if rm_on else "Turn on",
               f"{'Stop' if rm_on else 'Let'} {n} {'using' if rm_on else 'use'} your reMarkable?",
               {"name": n, "op": "off" if rm_on else "on"}, cls="small")])
    printers_list = a.get("printers") or []
    printers_problem = a.get("printers_problem")
    granted_printers = [p for p in printers_list if p.get("granted")]
    printer_rows = []
    for p in printers_list:
        pname = p["name"]
        if not p.get("present", True):
            meta = "no longer on this Mac"
        else:
            tags = [p.get("state") or "unknown"]
            if p.get("default"):
                tags.insert(0, "default")
            meta = ", ".join(tags)
            if p.get("description"):
                meta += f" — {p['description']}"
        if p.get("granted"):
            btn = button("printing", "Deny", f"Stop {n} printing on {pname}?",
                         {"name": n, "op": "deny", "what": pname}, cls="small")
        else:
            btn = button("printing", "Allow", f"Let {n} print files on {pname}?",
                         {"name": n, "op": "allow", "what": pname}, cls="small")
        printer_rows.append(h('<li><b>{p}</b> <span class="dim">({m})</span> {b}</li>',
                              p=pname, m=meta, b=btn))
    printing_parts = [
        h('<p>Choose which of this Mac\'s printers {n} may print files on when you ask (<code>print_file</code>). '
          'It cannot see or use printers that are not allowed.</p>', n=n),
    ]
    if printers_problem:
        printing_parts.append(h('<p class="warn">{t}</p>', t=printers_problem))
    if printer_rows:
        printing_parts.append(h('<ul class="lines">{r}</ul>', r=join(printer_rows)))
    elif not printers_problem:
        printing_parts.append(h('<p class="dim">No printers configured on this Mac.</p>'))
    if granted_printers:
        printing_parts.append(button("printing", "Deny all", f"Stop {n} printing on every printer?",
                                     {"name": n, "op": "off"}, cls="small"))
    printing_access = join(printing_parts)

    tn = a.get("tailnet") or {"hosts": [], "not_live": [], "problem": None, "editable": True}
    tailnet_rows = [h('<li>{hp} <span class="dim">· {k}</span> {b}</li>', hp=f"{r['host']}:{r['port']}",
                      k=f"keys: {', '.join(r['keys'])}" if r["keys"] else "no key names this host: its requests are "
                                                                            "refused until one does",
                      b=button("tailnet", "Revoke", f"Stop {n} calling {r['host']}:{r['port']}?",
                               {"name": n, "op": "revoke", "what": f"{r['host']}:{r['port']}"}, cls="small")
                      if tn["editable"] else "")
                    for r in tn["hosts"]]
    tailnet_access = join([
        h('<p>{n} may call these hosts of your tailnet through http_request, and only with one of its keys that names '
          'the host; its sandbox never reaches them.</p>', n=n),
        h('<ul class="lines">{r}</ul>', r=join(tailnet_rows)) if tailnet_rows else h('<p class="dim">none</p>'),
        h('<form class="act" data-post="/action/tailnet" data-confirm="Let {n} call this host of your tailnet (with '
          'one of its keys)?"{a}><input type="hidden" name="name" value="{n}"><input type="hidden" name="op" '
          'value="grant"><input name="what" placeholder="box.tailnet-name.ts.net:443" aria-label="host:port" '
          'required size="40"><button type="submit" class="small">Grant</button></form>', n=n,
          a=post_attrs("Access", actions.RUN_NOW_S)) if tn["editable"] else
        h('<p class="dim">SHAFT_TAILNET_GRANTS is set in the environment, which wins over the settings file: change '
          'it there.</p>'),
        h('<p class="warn">{p}</p>', p=tn["problem"]) if tn["problem"] else Html(""),
        h('<p class="dim">Saved, not live yet in {s}: restart it (Services) for conversations; cycles read it when '
          'they start.</p>', s=", ".join(tn["not_live"])) if tn["not_live"] else Html("")])

    unfiled_op = "revoke" if {"account": None} in a.get("meetings", []) else "grant"
    unfiled = h('<ul class="lines"><li>Unfiled meetings {b}</li></ul>',
                b=button("meetings", unfiled_op.title(), f"{unfiled_op.title()} access to unfiled meetings for {n}?",
                         {"name": n, "op": unfiled_op, "unfiled": "1"}, cls="small"))
    ar = a.get("apple_reminders", {})
    ar_parts = [h('<p>{problem}</p>', problem=ar.get("problem") or "Apple Reminders ready"),
                button("apple-reminders", "Turn off all lists" if ar.get("all") else "Allow all lists",
                       f"Change Apple Reminders access for {n}?",
                       {"name": n, "op": "off" if ar.get("all") else "on"}, cls="small")]
    if not ar.get("all"):
        for r in ar.get("lists", []):
            ar_parts.append(h('<p>{name} ({account}) {b}</p>', name=r["name"], account=r["account"],
                              b=button("apple-reminders", "Deny" if r["granted"] else "Allow",
                                       f"Change access to this list for {n}?",
                                       {"name": n, "op": "deny" if r["granted"] else "allow", "what": r["id"]},
                                       cls="small")))
    personal = {
        "apple-reminders": ("Apple Reminders", join(ar_parts)),
        "reminders": ("Reminders", reminder_access),
        "event-threads": ("Event threads", event_access),
        "wake-on-messages": ("Wake it when another instance writes to it", message_wake_access),
        "location": ("Your location", location_access),
        "printing": ("Your printers", printing_access),
        "remarkable": ("Your reMarkable", remarkable_access),
        "tabs": ("Your open browser tabs (shaft tabs)", _browser_tabs_access(n, a.get("browser_tabs", {}))),
        "screen": ("Your Mac's screen (shaft screen)", _screen_access(n, a.get("screen", {}))),
        "meetings": ("Meetings without an account", unfiled),
        "claude-notes": ("Notes from your Claude sessions", claude_access),
    }
    if row in personal:
        return _grant_block(f"access-personal-{row}", *personal[row])

    bat_op = "on" if a["battery_off"] else "off"
    battery = join([h('<p>The capability battery is <b>{s}</b> for {n}.</p>', s="off" if a["battery_off"] else "on",
                      n=n),
                    button("battery-switch", f"Switch the battery {bat_op}", f"switch the capability battery {bat_op} "
                           f"for {n}?", {"name": n, "op": bat_op}, cls="small")])
    account_keys = a.get("account_keys", {})
    keys = (h('<ul class="lines">{li}</ul>', li=join(
        h("<li>{k}{delete}</li>", k=k, delete=button(
            "account-delete", "Delete", "Delete this saved account? The account on the site stays.",
            {"name": n, "key": account_keys[k]}, cls="small") if k in account_keys else Html("")) for k in a["keys"]))
        if a["keys"] else h('<p class="dim">{n} has no keys of its own</p>', n=n))
    labels = {"auto": "Auto: where you last wrote to it", "web": "The web UI", "telegram": "Telegram"}
    reach = join([h('<p>Its messages to you notify you on: <b>{s}</b>. A message now would go to <b>{w}</b> — {why}.</p>'
                    '<p class="dim">Every message is in your web UI either way. While a conversation with {n} is open on '
                    'the web or Telegram, its messages alert you there.</p>', s=labels[a["channel"]], n=n,
                    w="the web UI" if a["channel_now"] == "web" else "Telegram", why=a["channel_why"]),
                  h('<div class="actions">{b}</div>', b=join(
                      button("channel", labels[v].split(":")[0], f"notify you of {n}'s messages on: {labels[v]}?",
                             {"name": n, "value": v}, "already set" if a["channel"] == v else "", cls="small")
                      for v in ("auto", "web", "telegram")))])
    if row == "cloud-cap":
        return cap

    def panels(sections) -> Html:
        return join(h('<section class="panel"{swap}><h2>{t}</h2>{b}</section>',
                      swap=Html(" data-row") if key else "", t=t, b=b)
                    for key, t, b in sections if not row or key == row)

    first = panels([("channel", "Where it reaches you (shaft channel)", reach),
                    ("", "Supervisor tools (shaft tools)", tool_switches(n, set(a["tools_off"]))),
                    ("", "Limits (shaft limits)", cap),
                    *([("", "Model usage", usage_panel(a["usage"]))] if a.get("usage") and not row else []),
                    ("jobs", "Scheduled jobs (shaft jobs)", jobs)])
    last = panels([("share", "Shared folders (shaft share)", share),
                   ("messenger", "Your Signal and WhatsApp (shaft messenger)", _messenger_access(n, a.get("messengers", []))),
                   ("shortcuts", "Your Shortcuts it may run (shaft shortcuts)", shortcut_access),
                   ("tailnet", "Your tailnet hosts it may call (shaft tailnet)", tailnet_access),
                   ("battery-switch", "Capability battery", battery),
                   ("account-delete", "Its own keys (shaft secret)", join([keys, h(
                       '<p class="dim">Set or delete a key in the app (Settings of the instance › Keys) or in your terminal: '
                       '<code>shaft secret {n} set &lt;key&gt; '
                       '--hosts …</code>. A value never passes through this page.</p>', n=n)]))])
    if row:
        return first + last
    personal_panel = h('<section class="panel"><h2>Personal</h2>{blocks}</section>',
                       blocks=join(_grant_block(f"access-personal-{key}", *part) for key, part in personal.items()))
    return join([first, _google_access(n, a), personal_panel, last])


def _browser_tabs_access(n: str, grant: dict) -> Html:
    on, alone = grant.get("on", False), grant.get("alone", False)
    linked = ", ".join(row["browser"] + (" (older extension: it cannot open pages until you press Reload on SHAFT Browser Tabs "
                       "in the browser's extensions page, or restart the browser)" if row.get("outdated") else "")
                       + (" (update or reload the extension to enable browser actions)" if grant.get("act") and not row.get("can_act") else "")
                       for row in grant.get("linked", []))
    items = [h("<li>{host} {b}</li>", host=host, b=button("tabs", "Allow", f"Remove the block on {host}?",
               {"name": n, "op": "allow", "value": host}, cls="small")) for host in grant.get("never", [])]
    return join([
        h('<p>Access is <b>{state}</b>. {linked}</p>',
          state="off" if not on else "on, including while working alone" if alone else "on, in conversations",
          linked=f"Connected browsers: {linked}." if linked else tabs.OFFLINE),
        h('<p>This grant can expose any open tab, including banking, mail and WhatsApp Web, and lets it open public '
          'pages in background tabs, signed in as you, without bringing the browser forward. Page content can reach '
          'the model provider and include instructions planted by a site.</p>'),
        button("tabs", "Turn off" if on else "Turn on", "" if on else f"Let {n} read your open browser tabs?",
               {"name": n, "op": "off" if on else "on"}, cls="small"),
        button("tabs", "Require a conversation" if alone else "Allow while working alone",
               "" if alone else f"Let {n} read your open browser tabs while working alone?",
               {"name": n, "op": "alone", "value": "off" if alone else "on"}, cls="small"),
        button("tabs", "Turn browser actions off" if grant.get("act") else "Act in my browser",
               "" if grant.get("act") else "Allow actions in conversation replies? Consequential actions ask first. Banking and payment sites are read only. SHAFT makes passwords for its own accounts and keeps them in Keys. Your passwords, codes, cards, and file inputs are yours. Stop in the browser.",
               {"name": n, "op": "act", "value": "off" if grant.get("act") else "on"}, cls="small") if on else h(""),
        _grant_list(items),
        h('<form class="act" data-post="/action/tabs"{a}><input type="hidden" name="name" value="{n}">'
          '<input type="hidden" name="op" value="never"><input name="value" aria-label="Host to block" '
          'placeholder="example.com" required><button type="submit" class="small">Block host and subdomains</button></form>',
          a=post_attrs("Access", actions.RUN_NOW_S), n=n),
    ])


def _screen_access(n: str, grant: dict) -> Html:
    on, alone = grant.get("on", False), grant.get("alone", False)
    linked = ", ".join(row["device"] + ("" if row.get("permission") else " (Screen Recording off)")
                       for row in grant.get("linked", []))
    items = [h("<li>{app} {b}</li>", app=app, b=button("screen", "Allow", f"Let {n} see {app} again?",
               {"name": n, "op": "allow", "value": app}, cls="small")) for app in grant.get("never", [])]
    return join([
        h('<p>Access is <b>{state}</b>. {linked}</p>',
          state="off" if not on else "on, including while working alone" if alone else "on, in conversations",
          linked=f"Connected Macs: {linked}." if linked else screen.OFFLINE),
        h('<p>When you ask, {n} sees the window in front or the whole screen of your Mac, whatever it shows. The image '
          'reaches the model provider and can include text written by others.</p>', n=n),
        button("screen", "Turn off" if on else "Turn on", "" if on else f"Let {n} look at your screen when you ask?",
               {"name": n, "op": "off" if on else "on"}, cls="small"),
        button("screen", "Require a conversation" if alone else "Allow while working alone",
               "" if alone else f"Let {n} look at your screen while working alone?",
               {"name": n, "op": "alone", "value": "off" if alone else "on"}, cls="small"),
        _grant_list(items),
        h('<form class="act" data-post="/action/screen"{a}><input type="hidden" name="name" value="{n}">'
          '<input type="hidden" name="op" value="never"><input name="value" aria-label="App to never capture" '
          'placeholder="com.example.app" required><button type="submit" class="small">Never capture this app</button>'
          '</form>', a=post_attrs("Access", actions.RUN_NOW_S), n=n),
    ])


def _messenger_id(name: str, op: str, app: str, chat: str) -> str:
    """The id of the conversation the form names, by id or exact name. The command line that runs the grant is logged: a
    person's name or number never goes on it."""
    from . import messengers
    from .core import messenger_grants
    if op == "revoke":
        found = {g["id"] for g in messenger_grants(name) if g["app"] == app and chat in (g["id"], g["name"])}
    else:
        try:
            found = {c.id for c in messengers.store(app).conversations() if chat in (c.id, c.name)}
        except (messengers.ReaderError, messengers.StoreError) as e:
            raise Refused(str(e)) from None
    if len(found) != 1:
        raise Refused(f"{len(found) or 'No'} conversation{'' if len(found) == 1 else 's'} with that exact name in "
                      f"{messengers.APPS[app]}" + (": choose it in the SHAFT app" if found else ""))
    return found.pop()


def _messengers(name: str) -> list[dict]:
    """Each app: {app, name, state, problem (what it needs, in words, or None), all, chats: [{id, name}] granted}. No
    conversation is listed here: the archives are opened only when the operator picks one."""
    from . import messages_reader
    from .core import messenger_grants
    from .messengers import ALL, APPS
    grants, states = messenger_grants(name), messages_reader.status()
    return [{"app": app, "name": title, "state": states[app], "problem": messages_reader.problem(app, states[app]),
             "all": any(g["app"] == app and g["chat"] == ALL for g in grants),
             "chats": [{"id": g["id"], "name": g["name"]} for g in grants if g["app"] == app and g["chat"] != ALL]}
            for app, title in APPS.items()]


def _messenger_access(n: str, found: list[dict]) -> Html:
    """The web's Signal and WhatsApp block: what is granted, one conversation by its name, or all of them."""
    parts = []
    for m in found:
        app, title = m["app"], m["name"]
        granted = ([("every conversation", {"all": "1"})] if m["all"] else []) \
            + [(c["name"], {"chat": c["id"]}) for c in m["chats"]]
        items = [h('<li>{c} {b}</li>', c=label,
                   b=button("messenger", "Revoke", f"Stop {n} reading {label} in {title}, and delete its copies?",
                            {"name": n, "op": "revoke", "app": app, **which}, cls="small")) for label, which in granted]
        grant = h('<form class="act" data-post="/action/messenger" data-confirm="Let {n} read this in your {t}? Read only: '
                  'it never sends or marks as read."{a}><input type="hidden" name="name" value="{n}"><input type="hidden" '
                  'name="op" value="grant"><input type="hidden" name="app" value="{app}"><input name="chat" '
                  'placeholder="a conversation\'s exact name" aria-label="{t} conversation"><label><input type="checkbox" '
                  'name="all" value="1">every conversation</label><button type="submit" class="small">Grant</button></form>',
                  n=n, t=title, app=app, a=post_attrs("Access", actions.RUN_NOW_S)) if m["problem"] is None else \
            h('<p class="dim">{p}</p>', p=m["problem"])
        parts.append(_grant_block(f"access-messenger-{app}", title, _grant_list(items) + grant))
    return join(parts)


def _shortcuts(name: str) -> dict:
    """{shortcuts: its grants with their names now, shortcuts_available: this Mac's, shortcuts_problem: why none
    could be listed (no Shortcuts here, or the list failed) or None}."""
    from . import shortcuts
    from .core import shortcut_grants
    try:
        rows, problem = shortcuts.available(), None
    except shortcuts.ShortcutError as e:
        rows, problem = [], str(e)
    now = {r["id"]: r["name"] for r in rows}
    return {"shortcuts": [{"id": g["id"], "name": now.get(g["id"], g["name"]),
                           "present": (g["id"] in now) if problem is None else None} for g in shortcut_grants(name)],
            "shortcuts_available": rows, "shortcuts_problem": problem}


def _printers(name: str) -> dict:
    """{printing: bool, printers: [{name, default, state, description, granted, present}], printers_problem: str|None}.
    Lists this Mac's printers in lpstat order with granted, followed by granted printers no longer on the Mac.
    When listing failed, lists only the granted printers with present true and state 'unknown'."""
    from . import printing
    from .core import printer_grants
    grants = printer_grants(name)
    granted_set = set(grants)
    try:
        rows, problem = printing.printers(), None
    except printing.PrintError as e:
        rows, problem = [], str(e)
    if problem is not None:
        out = [{"name": pname, "default": False, "state": "unknown", "description": None,
                "granted": True, "present": True} for pname in grants]
    else:
        present_names: set[str] = set()
        out = []
        for r in rows:
            pname = r["name"]
            present_names.add(pname)
            out.append({"name": pname, "default": bool(r.get("default")), "state": str(r.get("state") or "unknown"),
                        "description": r.get("description") or None, "granted": pname in granted_set, "present": True})
        for pname in grants:
            if pname not in present_names:
                out.append({"name": pname, "default": False, "state": "gone", "description": None,
                            "granted": True, "present": False})
    return {"printing": bool(grants), "printers": out, "printers_problem": problem}


def _remarkable(name: str) -> dict:
    """The instance's reMarkable switch and the tablet's pairing (remarkable.py): {on, paired, connect_url}."""
    from . import remarkable
    from .core import remarkable_enabled
    st = remarkable.status()
    return {"on": remarkable_enabled(name), "paired": st["paired"], "connect_url": st["connect_url"]}


def _archive(name: str) -> dict | None:
    """What it may see of the document archive; None while that cannot be read: the other access is shown anyway."""
    from . import archive, archive_access
    try:
        return archive_access.access(name)
    except (archive.Refused, OSError) as e:
        actions.log(f"{name}'s access to the document archive is not known: {e}")
        return None


def shared_rows(name: str) -> list[dict]:
    """The shared folders, with what the operator chose for each, and why one they let it change is read-only all the same."""
    from .core import shared_folders, shared_writable, write_refused
    writable = shared_writable(name)
    return [{"label": label, "path": str(p), "write": label in writable,
             **({"read_only_because": why} if label in writable and (why := write_refused(p)) else {})}
            for label, p in shared_folders(name).items()]


def access(name: str) -> dict:
    """What the Access page shows, from the readers the CLI verbs use."""
    from . import actions, allowances, apple_reminders, battery, cloudllm, google, jobs
    from .accounts import is_account
    from .core import event_threads_enabled, event_threads_quiet, location_enabled, reminders_enabled, wake_on_messages
    from .core import (calendar_grants, claude_notes, gdocs_grants, gdrive_grants, gchat_grants, describe_key, disabled_tools, instance_root,
                       mail_grants, mail_watch, read_secrets, meetings_grants)
    from . import channel, tailnet
    cap = cloudllm.daily_cap(name)
    now, why = channel.route(name)
    accounts = google.accounts()
    keys = sorted(read_secrets(instance_root(name)).items())
    return {"channel": channel.preference(name), "channel_now": now, "channel_why": why,
            "tools_off": sorted(disabled_tools(name)), "cloud_cap": cap, "cloud_cap_default": cloudllm.DAILY_USD,
            "cloud_cap_own": cap != cloudllm.DAILY_USD, "spent_today": cloudllm.spent_today(name),
            "jobs_off": jobs.jobs_off(name), "jobs_text": jobs.describe(name),
            "shared": shared_rows(name),
            "mail": mail_grants(name), "mail_watch": mail_watch(name), "calendar": calendar_grants(name), "gdrive": gdrive_grants(name), "docs": gdocs_grants(name), "gchat": gchat_grants(name), "accounts": sorted(accounts),
            "archive": _archive(name),
            "meetings": meetings_grants(name), "claude_notes": claude_notes(name),
            "reminders": reminders_enabled(name), "event_threads": event_threads_enabled(name),
            "event_threads_quiet": event_threads_quiet(name),
            "wake_on_messages": wake_on_messages(name),
            "apple_reminders": apple_reminders.access(name),
            "ask_first": actions.ask_first_access(name), "allowances": allowances.shown(name),
            "location": location_enabled(name), "remarkable": _remarkable(name), **_printers(name), "browser_tabs": tabs.access(name), "screen": screen.access(name), **_shortcuts(name), "messengers": _messengers(name),
            "tailnet": tailnet.access(name),
            "google_accounts": {alias: {k: data.get(k) for k in ("address", "client", "scope", "created")}
                                for alias, data in accounts.items()},
            "battery_off": battery.off_path(name).exists(),
            "usage": usage.summary(name),
            "keys": [describe_key(k, e) for k, e in keys],
            "account_keys": {describe_key(k, e): k for k, e in keys if is_account(e)}}

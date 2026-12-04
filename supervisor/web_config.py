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
import secrets as _secrets

from . import actions
from .core import SUP_DIR
from .web_actions import Refused, button, post_attrs
from .web_pages import Html, h, join

WHO = "web"
VERBS = ("config-set", "config-unset", "drive-set", "drive-remove", "limit", "jobs", "share", "mail", "calendar", "gdrive", "gchat",
         "meetings", "shortcuts", "claude-notes", "reminders", "event-threads", "location", "battery-switch", "channel", "orders-add", "orders-drop")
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
    if verb == "event-threads":
        if form.get("op") not in ("on", "off"):
            raise Refused("event threads on or off?")
        return _ran(["event-threads", name, form["op"]])
    if verb == "location":
        if form.get("op") not in ("on", "off"):
            raise Refused("location on or off?")
        return _ran(["location", name, form["op"]])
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
        if op not in ("grant", "revoke") or not alias:
            raise Refused("gchat grant or revoke needs an account")
        return _ran(["gchat", name, op, alias])

    if verb in ("mail", "calendar"):
        op = form.get("op", "")
        if op == "off":
            return _ran([verb, name, "off"])
        alias, what = form.get("alias", "").strip(), form.get("what", "").strip()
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
    from . import core, orders
    from .web_actions import button
    rows = [h('<li><b>{i}</b> {t} <span class="dim">· {by}, {at}{src}</span> {drop}</li>', i=o["id"], t=o["text"],
              by="yours" if o["by"] == "operator" else f"recorded by {name} from what you said",
              at=o["added_at"][:16].replace("T", " "), src=f" · {o['source']}" if o.get("source") else "",
              drop=button("orders-drop", "Drop", f"drop {name}'s standing order {o['id']}? It stops being shown to it "
                          "and its messages stop being checked against it.", {"name": name, "id": o["id"]},
                          cls="small")) for o in orders.listing(name)]
    held = [h('<li><b>{i}</b> {said} <span class="dim">· {n} of {need} messages passed</span></li>', i=c["id"],
              said=c["what_operator_said"], n=c["passes"], need=orders.CORRECTION_PASSES)
            for c in orders.corrections(name, core.INSTANCES / name)]
    add = h('<form class="act" data-post="/action/orders-add" data-reset="1" data-confirm="Add this standing order for '
            '{n}? It is shown to it verbatim in every run and conversation, and every message it sends you is checked '
            'against it."{a}><input type="hidden" name="name" value="{n}"><textarea name="text" rows="2" maxlength="{max}" '
            'required aria-label="standing order for {n}" placeholder="e.g. Retire the paper: do not ask again">'
            '</textarea><button type="submit" class="small">Add order</button></form>', n=name, max=orders.TEXT_MAX,
            a=post_attrs("Config", actions.RUN_NOW_S))
    return h('<section class="panel" data-row id="orders"><h2>Standing orders (shaft orders)</h2><p class="dim">'
             'Decisions that stay decided. {n} is shown each one verbatim in every run and conversation; a message it '
             'sends you that goes against one is refused by the judge with the order quoted. It can record an order it '
             'heard from you; only you drop one.</p>{list}{held}{add}</section>', n=name,
             list=h('<ul class="lines">{li}</ul>', li=join(rows)) if rows else h('<p class="dim">none</p>'),
             held=h('<h3>Corrections still checked on its messages (each until {need} in a row pass)</h3>'
                    '<ul class="lines">{li}</ul>', need=orders.CORRECTION_PASSES, li=join(held)) if held else Html(""),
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
        rows.append(h('<li>{alias} · {address} · client {client} · granted {scopes} · since {since}'
                      '{missing}{login}</li>', alias=alias, address=data.get("address", "?"), client=data.get("client", "?"),
                      scopes=", ".join(sorted(google.scopes(data))) or "none", since=data.get("created", "?"),
                      missing=join(h('<p>{m} <a href="https://console.cloud.google.com/auth/scopes">Google Cloud Data Access</a></p>',
                                     m=m) for m in missing), login=login))
    return h('<ul class="lines">{r}</ul>', r=join(rows))


def _mail_scope(label: str) -> dict:
    """A mail grant's fields in a form: its label, or all=1 for the whole mailbox."""
    return {"all": "1"} if label == "*" else {"what": label}


def usage_panel(u: dict) -> Html:
    """The Model usage section: today, 7 and 30 days of the instance's own model calls, and what its provider says is
    left (usage.summary)."""
    from . import usage
    from .web_views import table
    rows = []
    for p in u["periods"]:
        cached = f" ({p['cached_tokens'] * 100 // p['input_tokens']}% cached)" if p["input_tokens"] else ""
        rows.append([p["label"], f"{p['calls']:,}", usage.tokens(p["input_tokens"]) + cached,
                     usage.tokens(p["output_tokens"]), usage.cost(p), f"{p['errors']:,}"])
        for m in p["models"]:
            rows.append(([h('<span class="dim">↳ {m}</span>', m=m["model"]), f"{m['calls']:,}",
                          usage.tokens(m["input_tokens"]), usage.tokens(m["output_tokens"]), usage.cost(m),
                          f"{m['errors']:,}"], "dim"))
    parts = [h('<p>Model now: <b>{m}</b></p>', m=u["model"] or "not set"),
             table(["period", "calls", "tokens in", "tokens out", "cost", "errors"], rows, "num")]
    if u.get("allowance") is None:
        parts.append(h('<p class="dim">This provider reports no allowance to SHAFT.</p>'))
    for a in u.get("allowances", [u["allowance"]] if u.get("allowance") else []):
        parts.append(_allowance_line(a))
    if u.get("unreadable_rows"):
        parts.append(h('<p class="warn">{n} ledger line(s) could not be read and are not counted</p>',
                       n=u["unreadable_rows"]))
    return join(parts)


def _allowance_line(a: dict) -> Html:
    """One provider's allowance: the instance's own, or another plan it could switch to ("not in use")."""
    from . import usage
    other = Html("") if a.get("in_use", True) else Html(' <span class="dim">(not in use by this instance)</span>')
    if a.get("error"):
        return h('<p class="warn">{p}: {e}</p>', p=a["provider"], e=a["error"])
    if a["kind"] == "plan":
        lines = [usage.window_text(w) for w in a["windows"]] or [a.get("note", "")]
        return h('<p>{p} plan allowance{o}: {l}</p>', p=a["provider"], o=other, l="; ".join(lines))
    if a.get("limit_usd") is not None:
        text = f"${a['remaining_usd'] or 0:.2f} left of ${a['limit_usd']:.2f}" + (
            f" (resets {a['limit_reset']})" if a.get("limit_reset") else "")
    else:
        text = "no credit limit on this key"
    if a.get("used_today_usd") is not None:
        text += f"; the key spent ${a['used_today_usd']:.2f} today, ${a['used_month_usd'] or 0:.2f} this month " \
                "(every instance using it)"
    return h('<p>OpenRouter key: {t}</p>', t=text)


def access_page(name: str, a: dict, row: str = "") -> Html:
    from .web_actions import tool_switches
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
    folders = [h('<li>{p} <span class="dim">as shared/{l}/</span> {stop}</li>', p=f["path"], l=f["label"],
                 stop=button("share", "Stop sharing", f"stop sharing {f['path']} with {n}?",
                             {"name": n, "folder": "off", "which": f["path"]}, cls="small"))
               for f in a["shared"]]
    share = join([h('<p>{s}</p>', s=f"{n} may read these folders (read-only), from its next run:" if folders
                    else f"{n} has no shared folder"),
                  h('<ul>{li}</ul>', li=join(folders)) if folders else Html(""),
                  h('<form class="act" data-post="/action/share" data-confirm="Let {n} read this folder too (read-only, '
                    'as shared/<its name>/), from its next run?"{a}><input type="hidden" name="name" value="{n}">'
                    '<input type="hidden" name="op" value="add"><input name="folder" placeholder="/Users/…/a folder" aria-label="folder" required size="40">'
                    '<button type="submit" class="small">Share</button></form>', n=n,
                    a=post_attrs("Access", actions.RUN_NOW_S)),
                  button("share", "Stop sharing all", f"stop sharing every folder with {n}?",
                         {"name": n, "folder": "off"}, cls="small") if len(folders) > 1 else Html("")])
    accounts = a["accounts"]
    acct_opts = join(h('<option value="{x}">{x}</option>', x=x) for x in accounts)

    def grants(kind: str, items: list[dict], what_key: str, what_label: str) -> Html:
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
                                 f"Allow {n} to leave drafts for {g['account']}/{g['label']}? This never allows sending."),
                                {"name": n, "op": "revoke-draft" if g.get("draft") else "grant-draft",
                                 "alias": g["account"], **_mail_scope(g["label"])}, cls="small")])),
                  b=button(kind, "Revoke", f"revoke {n}'s {kind} grant {g['account']}/{g[what_label]}? From its next "
                           f"{kind} call.", {"name": n, "op": "revoke", "alias": g["account"],
                                             **(_mail_scope(g[what_key]) if kind == "mail" else {"what": g[what_key]})},
                           cls="small")) for g in items]
        grant = (h('<form class="act" data-post="/action/{k}" data-confirm="Let {n} read this {thing}? The check is '
                   'made by the CLI. {confirm}"{a}><input type="hidden" name="name" value="{n}"><input type="hidden" name="op" '
                   'value="grant"><select name="alias" aria-label="account">{o}</select><input name="what" '
                   'placeholder="{ph}" aria-label="{thing}"{req}>{writable}<button type="submit" class="small">Grant</button>'
                   '</form>', k=kind, n=n, o=acct_opts, thing="label" if kind == "mail" else "calendar",
                   req=Html("") if kind == "mail" else Html(" required"),
                   ph="label" if kind == "mail" else "primary, a title or an ID",
                   confirm=WRITE_CONFIRM if kind == "calendar" else "With whole mailbox ticked it reads every thread.",
                   writable=Html('<label><input type="checkbox" name="writable" value="1">writable</label>')
                            if kind == "calendar" else Html('<label><input type="checkbox" name="all" value="1">whole '
                                                            'mailbox (no label: every thread but drafts, trash and '
                                                            'spam)</label>'),
                   a=post_attrs("Access", actions.RUN_NOW_S))
                 if accounts else h('<p class="dim">No Google account logged in: <code>shaft google login …</code> in '
                                    'your terminal.</p>'))
        off = button(kind, f"Revoke all {kind}", f"revoke every {kind} grant of {n}?", {"name": n, "op": "off"},
                     "" if items else "none granted", cls="small")
        return join([h('<ul class="lines">{r}</ul>', r=join(rows)) if rows else h('<p class="dim">none</p>'), grant, off])

    drive_items = a.get("gdrive", [])
    drive_rows = [h('<li>{alias} ({reach}) {b}</li>', alias=g["account"], reach=g["reach"],
                    b=button("gdrive", "Revoke", f"revoke {n}'s Drive grant {g['account']} and delete its copies?",
                             {"name": n, "op": "revoke", "alias": g["account"]}, cls="small")) for g in drive_items]
    drive_grant = (h('<form class="act" data-post="/action/gdrive" data-confirm="Let {n} read this Google Drive account? '
                     'If everything is ticked, files shared by strangers also reach the instance."{a}>'
                     '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                     '<select name="alias" aria-label="account">{o}</select>'
                     '<label><input type="checkbox" name="all" value="1">everything, including files shared from outside'
                     '</label><button type="submit" class="small">Grant</button></form>',
                     n=n, o=acct_opts, a=post_attrs("Access", actions.RUN_NOW_S)) if accounts else
                   h('<p class="dim">No Google account logged in: <code>shaft google login …</code> in your terminal.</p>'))
    drive_access = join([h('<ul class="lines">{r}</ul>', r=join(drive_rows)) if drive_rows else
                         h('<p class="dim">none</p>'), drive_grant,
                         button("gdrive", "Revoke all Drive", f"revoke every Drive grant of {n} and delete its copies?",
                                {"name": n, "op": "off"}, "" if drive_items else "none granted", cls="small")])

    chat_items = a.get("gchat", [])
    chat_rows = [h('<li>{alias} {b}</li>', alias=g["account"],
                    b=button("gchat", "Revoke", f"revoke {n}'s Chat grant {g['account']} and delete its copies?",
                             {"name": n, "op": "revoke", "alias": g["account"]}, cls="small")) for g in chat_items]
    chat_grant = (h('<form class="act" data-post="/action/gchat" data-confirm="Let {n} read every Google Chat conversation on this account? '
                     'Downloads are deleted on revoke."{a}>'
                     '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                     '<select name="alias" aria-label="account">{o}</select>'
                     '<button type="submit" class="small">Grant</button></form>',
                     n=n, o=acct_opts, a=post_attrs("Access", actions.RUN_NOW_S)) if accounts else
                   h('<p class="dim">No Google account logged in: <code>shaft google login …</code> in your terminal.</p>'))
    chat_access = join([h('<ul class="lines">{r}</ul>', r=join(chat_rows)) if chat_rows else
                         h('<p class="dim">none</p>'), chat_grant,
                         button("gchat", "Revoke all Chat", f"revoke every Chat grant of {n} and delete its copies?",
                                {"name": n, "op": "off"}, "" if chat_items else "none granted", cls="small")])

    meeting_rows = [h('<li>{alias} {b}</li>', alias=g["account"],
                      b=button("meetings", "Revoke", f"Revoke the meeting grant for {g['account']}?",
                               {"name": n, "op": "revoke", "alias": g["account"]}, cls="small"))
                    for g in a.get("meetings", []) if g["account"] is not None]
    op = "revoke" if {"account": None} in a.get("meetings", []) else "grant"
    meeting_rows.append(h('<li>Unfiled meetings {b}</li>',
                          b=button("meetings", op.title(), f"{op.title()} access to unfiled meetings for {n}?",
                                   {"name": n, "op": op, "unfiled": "1"}, cls="small")))
    meeting_grant = (h('<form class="act" data-post="/action/meetings" '
                       'data-confirm="Let {n} read transcripts filed under this account?"{a}>'
                       '<input type="hidden" name="name" value="{n}"><input type="hidden" name="op" value="grant">'
                       '<select name="alias" aria-label="account">{o}</select>'
                       '<button type="submit" class="small">Grant</button></form>',
                       n=n, o=acct_opts, a=post_attrs("Access", actions.RUN_NOW_S)) if accounts else
                     h('<p class="dim">No Google account logged in.</p>'))
    meeting_access = join([h('<ul class="lines">{r}</ul>', r=join(meeting_rows)), meeting_grant])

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
    event_access = join([
        h('<p>Event threads: <b>{s}</b>. When on, each relevant event on the calendars granted to {n} (timed, not '
          'declined, with someone else invited) opens as a thread in your sidebar a day ahead, which {n} prepares with '
          'what you need for it; the thread of an event you never wrote in closes after it.{g}</p>',
          s="on" if events_on else "off", n=n,
          g="" if a["calendar"] else " No calendar is granted to it yet, so none opens."),
        button("event-threads", "Turn off" if events_on else "Turn on",
               f"{'Stop opening' if events_on else 'Open'} threads for {n}'s calendar events?",
               {"name": n, "op": "off" if events_on else "on"}, cls="small")])
    location_on = a.get("location", False)
    location_access = join([
        h('<p>Your location: <b>{s}</b>. When on, {n} sees where you are as the SHAFT iPhone app shares it (the places '
          'you arrive at and leave, and larger moves; iPhone app: Settings › Location), in every prompt as context. '
          'It never sees it while this is off.</p>', s="on" if location_on else "off", n=n),
        button("location", "Turn off" if location_on else "Turn on",
               f"{'Stop' if location_on else 'Let'} {n} {'seeing' if location_on else 'see'} where you are?",
               {"name": n, "op": "off" if location_on else "on"}, cls="small")])

    bat_op = "on" if a["battery_off"] else "off"
    battery = join([h('<p>The capability battery is <b>{s}</b> for {n}.</p>', s="off" if a["battery_off"] else "on",
                      n=n),
                    button("battery-switch", f"Switch the battery {bat_op}", f"switch the capability battery {bat_op} "
                           f"for {n}?", {"name": n, "op": bat_op}, cls="small")])
    keys = (h('<ul class="lines">{li}</ul>', li=join(h("<li>{k}</li>", k=k) for k in a["keys"])) if a["keys"]
            else h('<p class="dim">{n} has no keys of its own</p>', n=n))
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
    sections = [("channel", "Where it reaches you (shaft channel)", reach),
                ("", "Supervisor tools (shaft tools)", tool_switches(n, set(a["tools_off"]))),
                ("", "Limits (shaft limits)", cap),
                *([("", "Model usage", usage_panel(a["usage"]))] if a.get("usage") and not row else []),
                ("jobs", "Scheduled jobs (shaft jobs)", jobs),
                ("share", "Shared folders (shaft share)", share),
                ("mail", "Your mail it may read (shaft mail)", grants("mail", a["mail"], "label", "label")),
                ("calendar", "Your calendars (shaft calendar)", grants("calendar", a["calendar"], "calendar", "name")),
                ("gdrive", "Your Drive it may read (shaft gdrive)", drive_access),
                ("gchat", "Your Google Chat it may read (shaft gchat)", chat_access),
                ("meetings", "Meeting transcripts it may read (shaft meetings)", meeting_access),
                ("shortcuts", "Your Shortcuts it may run (shaft shortcuts)", shortcut_access),
                ("claude-notes", "Notes from your Claude sessions (shaft claude-notes)", claude_access),
                ("reminders", "Reminders (shaft reminders)", reminder_access),
                ("event-threads", "Event threads (shaft event-threads)", event_access),
                ("location", "Your location (shaft location)", location_access),
                ("", "Google accounts", google_accounts(n, a.get("google_accounts", {}))),
                ("battery-switch", "Capability battery", battery),
                ("", "Its own keys (shaft secret): names only", join([keys, h(
                    '<p class="dim">Set or delete a key in your terminal: <code>shaft secret {n} set &lt;key&gt; '
                    '--hosts …</code>. A value never passes through this page.</p>', n=n)]))]
    return join(h('<section class="panel"{swap}><h2>{t}</h2>{b}</section>',
                  swap=Html(" data-row") if key else "", t=t, b=b) for key, t, b in sections if not row or key == row)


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


def access(name: str) -> dict:
    """What the Access page shows, from the readers the CLI verbs use."""
    from . import battery, cloudllm, google, jobs, usage
    from .core import event_threads_enabled, location_enabled, reminders_enabled
    from .core import (calendar_grants, claude_notes, gdrive_grants, gchat_grants, describe_key, disabled_tools, instance_root,
                       mail_grants, read_secrets, meetings_grants, shared_folders)
    from . import channel
    cap = cloudllm.daily_cap(name)
    now, why = channel.route(name)
    accounts = google.accounts()
    return {"channel": channel.preference(name), "channel_now": now, "channel_why": why,
            "tools_off": sorted(disabled_tools(name)), "cloud_cap": cap, "cloud_cap_default": cloudllm.DAILY_USD,
            "cloud_cap_own": cap != cloudllm.DAILY_USD, "spent_today": cloudllm.spent_today(name),
            "jobs_off": jobs.jobs_off(name), "jobs_text": jobs.describe(name),
            "shared": [{"label": label, "path": str(p)} for label, p in shared_folders(name).items()],
            "mail": mail_grants(name), "calendar": calendar_grants(name), "gdrive": gdrive_grants(name), "gchat": gchat_grants(name), "accounts": sorted(accounts),
            "meetings": meetings_grants(name), "claude_notes": claude_notes(name),
            "reminders": reminders_enabled(name), "event_threads": event_threads_enabled(name),
            "location": location_enabled(name), **_shortcuts(name),
            "google_accounts": {alias: {k: data.get(k) for k in ("address", "client", "scope", "created")}
                                for alias, data in accounts.items()},
            "battery_off": battery.off_path(name).exists(),
            "usage": usage.summary(name),
            "keys": [describe_key(k, e) for k, e in sorted(read_secrets(instance_root(name)).items())]}

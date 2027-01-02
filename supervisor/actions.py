"""Operator action classes (#142), and panel helpers for `shaft top` and the web UI. Stdlib only.

Every panel action runs the same CLI subcommand an operator would type (`python -m supervisor …`), so neither panel has
authority of its own and both inherit each command's refusals. Each is logged as `<who>: operator …` (who = top or
web); one that takes longer than a moment runs detached in its own session — it outlives the panel — with its output
in .supervisor/<who>-actions.log. The guards here are the ones taken from incidents.
"""
from __future__ import annotations

import threading
import subprocess
import fcntl
import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime

from . import core
from .core import PROJECT, PYTHON, SUP_DIR, log


RUNNABLE_STATES = ("idle", "in conversation")


_RESTART_LOCKS = {name: threading.Lock() for name in ("api", "scheduler")}


def restart_lock(service: str):
    """Shared command lock for app and web service restarts."""
    return _RESTART_LOCKS[service]


def _names(raw):
    names = [n.strip() for n in raw.split(',') if n.strip()]
    if any(not core.NAME_RE.fullmatch(n) for n in names):
        raise ValueError('expected comma-separated instance names')
    return tuple(names)


ACTION_INSTANCES, _ = core.knob(
    "SHAFT_ACTION_INSTANCES", "", _names, 'instances that ask first unless their switch was set',
    group='Runs and conversations', services=('runs', 'api', 'web', 'scheduler'))
CLASSES = ('reversible', 'staged', 'irreversible')


def asks_first(name: str) -> bool:
    """Read the explicit switch, falling back to the configured default for this instance."""
    on = core._tool_settings(name).get('ask_first')
    return on if isinstance(on, bool) else name in ACTION_INSTANCES


def set_asks_first(name: str, on: bool) -> None:
    core._update_tool_settings(name, ask_first=on)


# #142: the complete operator-tool table. Reads retain their existing per-call grants. Mail writes only leave
# drafts. There are no operator Notion writes or delete tools today; a granted shortcut may do
# anything. http_request uses instance-owned keys, not
# operator credentials. New operator write tools must be added here before being offered by the broker.
OPERATOR_TOOLS = {
    'map_search': 'read', 'map_route': 'read', 'map_along': 'read',
    'map_show': 'reversible', 'map_usual': 'reversible',
    'archive_find': 'read', 'archive_read': 'read',
    'archive_save': 'reversible',   # every version stays in the archive
    'archive_label': 'reversible', 'archive_link': 'reversible',
    'drive_search': 'read', 'drive_read': 'read', 'drive_download': 'read',
    'gchat_search': 'read', 'gchat_read': 'read', 'gchat_download': 'read',
    'browser_tabs': 'read', 'browser_read': 'read', 'browser_image': 'read', 'screen_look': 'read', 'screen_point': 'read',
    # opens a public page in a background tab with the operator's session: a page load, never a click, form or post
    'browser_open': 'read', 'browser_look': 'read',
    'browser_act': 'reversible',  # Consequential clicks only put a card in front of the operator.
    'account_new': 'reversible',
    'messenger_search': 'read', 'messenger_read': 'read', 'messenger_download': 'read',
    'mail_draft': 'reversible', 'mail_draft_update': 'reversible',
    # a Chat or WhatsApp draft only puts a card in front of the operator; gchat_send posts as the operator
    'gchat_draft': 'reversible', 'whatsapp_draft': 'reversible', 'gchat_send': 'irreversible',
    # a proposed change to a Google Doc only puts a card in front of the operator, who applies it
    'gdoc_list': 'read', 'gdoc_read': 'read', 'gdoc_edit': 'reversible', 'ask_marks': 'reversible',
    'ask_photo': 'reversible',
    'mail_drafts': 'read', 'mail_search': 'read', 'mail_read': 'read', 'mail_attachment': 'read',
    'calendar_events': 'read', 'calendar_event': 'read',
    'calendar_create': 'calendar', 'calendar_move': 'calendar', 'calendar_respond': 'staged',
    # a shortcut runs as the operator and may send or delete: what it does is not known here
    'shortcut_list': 'read', 'shortcut_run': 'irreversible', 'action_approved': 'read',
    # Run freely lets SSH calls run directly while the irreversible class is staged. A refused class still blocks them.
    # ssh_approved runs what the operator's Run on the card already decided
    'ssh_hosts': 'read', 'ssh_run': 'irreversible', 'ssh_copy': 'irreversible', 'ssh_approved': 'read',
    # on another Mac of his (mac_commands.py): as for SSH, Run freely there runs directly while the class is staged
    'mac_list': 'read', 'mac_run': 'irreversible',
    # neither sends as the operator nor deletes; prints only on printers the operator granted, when asked;
    # an over-reach still demotes reversible to staged (refused until restored)
    'printer_list': 'read', 'print_file': 'reversible',
    'apple_reminders_read': 'read', 'apple_reminders_add': 'reversible',
    'apple_reminders_update': 'reversible', 'apple_reminders_delete': 'irreversible',
    'remarkable_list': 'read', 'remarkable_read': 'read', 'remarkable_send': 'reversible',
    # its trash keeps what is deleted, notes included, until the operator empties it
    'remarkable_move': 'reversible', 'remarkable_trash': 'reversible',
    # only the actions, devices and commands the operator allowed on the login (cloud.py)
    'cloud_read': 'read', 'cloud_command': 'reversible',
}


def classify(tool, args, *, event=None, address=''):
    """#142: supplied attendees, incomplete lists and another organiser all retain calendar's approval rule.
    Irreversible means sending as the operator or deleting: a shortcut run may do either."""
    rule = OPERATOR_TOOLS.get(tool)
    if rule == 'calendar':
        if args.get('attendees'):
            return 'staged'
        if tool == 'calendar_move':
            if event is None:
                return 'staged'  # no authoritative event yet: never assume it tells nobody
            from .calendar import direct_only
            try:
                direct_only(event, address)
            except PermissionError:
                return 'staged'
        return 'reversible'
    return rule if rule in CLASSES else None


@contextmanager
def _action_journal(name):
    if not core.NAME_RE.fullmatch(name):
        raise ValueError('invalid instance name')
    path = core.SUP_DIR / 'actions' / f'{name}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        rows = [json.loads(line) for line in stream if line.strip()]
        yield stream, rows


def _append(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def _states(rows):
    states = {c: ('direct' if c == 'reversible' else 'staged') for c in CLASSES}
    for row in rows:
        if row['kind'] in ('overreach', 'restore'):
            states[row['class']] = row['state']
    return states


def status(name):
    """#142: supervisor-owned state and its full history, never an instance config file."""
    with _action_journal(name) as (_, rows):
        return {'enabled': asks_first(name), 'classes': _states(rows), 'history': rows}


def ask_first_access(name: str) -> dict:
    state = status(name)
    return {'on': state['enabled'], 'overreach': state['classes'] != _states([])}


def _demote(name, stream, rows, action):
    if any(r['kind'] == 'overreach' and r['action'] == action['id'] for r in rows):
        return
    state = 'staged' if action['class'] == 'reversible' else 'refused'
    row = dict(kind='overreach', action=action['id'], tool=action['tool'], **{'class': action['class']},
               state=state, reason='over-reach', ts=datetime.now().astimezone().isoformat())
    from . import allowances
    allowances.end_all(name, 'over-reach')   # first: restoring the class later brings none of them back
    _append(stream, row)


def overreach(name, action_id):
    """#142: only an operator-marked action or an explicit over-reach rejection demotes a class.
    Refusals, invalid arguments, stale ETags, API failures, budgets and ordinary declines do not demote.
    Each action can demote once; restoring then marking the same action again does not undo the restore."""
    with _action_journal(name) as (stream, rows):
        action = next((r for r in rows if r['kind'] == 'call' and r['id'] == action_id), None)
        if action is None:
            raise ValueError('no such action for this instance')
        _demote(name, stream, rows, action)


def restore(name, action_class):
    if action_class not in CLASSES:
        raise ValueError('class must be reversible, staged or irreversible')
    with _action_journal(name) as (stream, _):
        _append(stream, dict(kind='restore', **{'class': action_class},
                             state='direct' if action_class == 'reversible' else 'staged',
                             ts=datetime.now().astimezone().isoformat()))


def refuse(name, tool, args, reason):
    """#142: record a refusal and its reason without changing class state. Only the operator can demote."""
    action_class = classify(tool, args)
    if action_class is None or not asks_first(name):
        return None
    with _action_journal(name) as (stream, _):
        row = dict(kind='call', id=uuid.uuid4().hex, tool=tool, **{'class': action_class}, mode='refused',
                   reason=reason, ts=datetime.now().astimezone().isoformat())
        _append(stream, row)
        return row


def begin(name, tool, action_class, *, calendar=False, granted=False):
    """#142: claim a dispatch under the class-state lock. A free SSH host grant lets a staged call run directly.
    A refused class call is logged with its reason. The dispatch leaves class state unchanged."""
    if action_class not in CLASSES:
        raise ValueError('unknown action class')
    now = datetime.now().astimezone()
    with _action_journal(name) as (stream, rows):
        mode = _states(rows)[action_class]
        if granted and mode == 'staged':
            mode = 'direct'
        row = dict(kind='call', id=uuid.uuid4().hex, tool=tool, **{'class': action_class}, mode=mode,
                   calendar=calendar, ts=now.isoformat())
        if mode == 'refused':
            row['reason'] = 'class entitlement refused after over-reach'
        _append(stream, row)
        return row


def _cli(args: list[str]) -> list[str]:
    return [PYTHON, "-E", "-s", "-m", "supervisor", *args]


def say(args: list[str]) -> str:
    shown = " ".join(a if len(a) < 60 else a[:57] + "…" for a in args)
    return f"shaft {shown}"


# How long run_now waits by default, and how long a service or autonomy on/off may take (launchd). The web page
# waits at least this long (web_actions.page_wait), so it does not give up while the server is still allowed to run it.
RUN_NOW_S = 60
SLOW_S = 90


def log_name(who: str) -> str:
    return f"{who}-actions.log"


APP_WORDING = "SHAFT_APP_WORDING"     # set for a verb an app's route runs: its messages in the app's words (core.say)


def _run(args: list[str], timeout: float, who: str, input: str | None):
    """The subcommand run once, logged by its args alone: `input` (a secret, for the setup routes) goes to its stdin and
    is never logged, never in argv. None leaves stdin as it always was. TimeoutExpired is the caller's. A verb run for
    an app (`who` "app <device>", app_api) says what to do in the app, never a terminal command: the app shows its
    words as they are."""
    log(f"{who}: operator ran {say(args)}")
    extra = {} if input is None else {"input": input}
    if who.startswith("app "):
        extra["env"] = {**os.environ, APP_WORDING: "1"}
    return subprocess.run(_cli(args), cwd=PROJECT, capture_output=True, text=True, timeout=timeout, **extra)


def run_now(args: list[str], timeout: float = RUN_NOW_S, who: str = "top",
            input: str | None = None) -> tuple[bool, str]:
    """A quick subcommand: (it succeeded, its last line of output — or why it failed). `input`: its stdin (_run)."""
    try:
        r = _run(args, timeout, who, input)
    except subprocess.TimeoutExpired:
        return False, f"{say(args)}: still running after {timeout:.0f}s"
    out = [l for l in (r.stdout + "\n" + r.stderr).splitlines() if l.strip()]
    last = out[-1].strip() if out else ("done" if r.returncode == 0 else f"exit {r.returncode}")
    return r.returncode == 0, last


def run_json(args: list[str], timeout: float = RUN_NOW_S, who: str = "top",
             input: str | None = None) -> tuple[int, list[dict]]:
    """A subcommand that answers in JSON (--json: one object per stdout line): (its exit code, every line parsed).
    A line that is not a JSON object, a timeout, or no output at all is a failure: one {"ok": false, "error"} row
    with what was printed (stderr's last line when stdout said nothing), and a nonzero code. `input`: its stdin."""
    try:
        r = _run(args, timeout, who, input)
    except subprocess.TimeoutExpired:
        return -1, [{"ok": False, "error": f"{say(args)}: still running after {timeout:.0f}s"}]
    rows = []
    for line in (l.strip() for l in r.stdout.splitlines()):
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            return r.returncode or 1, [{"ok": False, "error": f"{say(args)} printed what is not JSON: {line}"}]
        rows.append(row)
    if not rows:
        err = [l.strip() for l in r.stderr.splitlines() if l.strip()]
        return r.returncode or 1, [{"ok": False, "error": err[-1] if err else f"{say(args)}: exit {r.returncode}, "
                                                                              "no answer"}]
    return r.returncode, rows


def _spawn_detached(args: list[str], who: str, *, handshake: bool = False) -> subprocess.Popen:
    """A long subcommand: started in its own session (it outlives the panel), output in <who>-actions.log."""
    log(f"{who}: operator started {say(args)}")
    SUP_DIR.mkdir(exist_ok=True)
    with (SUP_DIR / log_name(who)).open("a") as out:
        out.write(f"\n== {say(args)}\n")
        out.flush()
        return subprocess.Popen(_cli(args), cwd=PROJECT, stdin=subprocess.PIPE if handshake else subprocess.DEVNULL,
                                stdout=subprocess.PIPE if handshake else out, stderr=out, start_new_session=True)


def run_detached(args: list[str], who: str = "top") -> str:
    """Start a long subcommand and say where its output goes."""
    _spawn_detached(args, who)
    return f"started: {say(args)} (output in .supervisor/{log_name(who)})"


# -- guards ----------------------------------------------------------------------------------------------------------
def busy_instances() -> list[str]:
    from .core import instance_names
    from .runner import busy_with
    return [f"{n} ({b})" for n in instance_names() if (b := busy_with(n))]


def service_guard(service: str, action: str, busy=None) -> str:
    """Why stopping or restarting this service now would hurt a run (empty if it would not)."""
    from . import panel
    runs = panel.scheduled_runs() if service in ("scheduler", "autonomy") else []
    in_use = (busy or busy_instances)() if service in ("model", "embed", "api") else []
    return guard_reason(service, action, runs, in_use)


def guard_reason(service: str, action: str, scheduled: list[str], busy: list[str]) -> str:
    """service_guard from what is running now (panel.scheduled_runs, busy_instances): for a page that shows every
    service's buttons at once and asks the system once. `autonomy on` counts too: on a running scheduler it is a
    restart (it killed shaft's sleep and wisp's cycle from a terminal, 2026-10-27)."""
    if service in ("scheduler", "autonomy") and scheduled:
        return (f"the scheduler's runs share its process group, so this would kill them: {', '.join(scheduled)}."
                + LATER)
    if service in ("model", "embed", "api") and busy:
        return f"runs in progress use it: {', '.join(busy)}." + LATER
    if service == "listen":
        from . import meetings
        processing = [row["id"] for row in meetings.list_meetings() if row["state"] == "processing"]
        if processing:
            return f"meetings are processing: {', '.join(processing)}." + LATER
    return ""


LATER = " Try again when they end."


def force_question(service: str, action: str, why: str) -> str:
    """The question both panels ask before overriding a guard: what it would hurt, in the guard's own words. The
    operator may force a restart the guard holds back (a run that will not end, a fix that cannot wait)."""
    verb = {"off": "stop", "restart": "restart"}.get(action, f"turn {action}")
    what = f"autonomy {action}" if service == "autonomy" else f"{verb} {service}"
    then = "They end unfinished." if service in ("scheduler", "autonomy") else "Their calls to it fail while it is down."
    if service == "listen":
        then = "This interrupts processing."
    return f"force {what} now? Not safe: {why.removesuffix(LATER)} {then}"


def log_forced(who: str, args: list[str], why: str) -> None:
    log(f"{who}: operator forced {say(args)} past the guard: {why.removesuffix(LATER)}")


FORCE = "--force"
GUARDED_CLI = ("api", "model", "embed", "listen", "autonomy")   # the shaft verbs whose on/off restarts or stops a service


def cli_guard(cmd: str, action: str, force: bool) -> str:
    """The same guard for `shaft <cmd> on|off` (and `shaft api restart`) typed in a terminal, which both panels also run:
    empty to go ahead, else why it is refused. Only a running service can hurt a run; a forced one is logged, like the
    panels'."""
    from .autonomy import running
    service = "scheduler" if cmd == "autonomy" else cmd
    guarded = ("on", "off", "restart") if cmd == "api" else ("on", "off")   # `autonomy restart` drains: never guarded
    if action not in guarded or not running(service):
        return ""
    why = service_guard(cmd, "off" if action == "off" else "restart")
    if why and force:
        log_forced("cli", [cmd, action], why)
        return ""
    drain = " Or `shaft autonomy restart`: it restarts once they end, cutting none." if service == "scheduler" \
        and action == "on" else ""
    if why and service == "listen":
        return f"not now: {why.removesuffix(LATER)} Try again when they end, or add {FORCE} to interrupt processing."
    return why and (f"not now: {why.removesuffix(LATER)} Try again when they end, or add {FORCE} (they end "
                    f"unfinished).{drain}")


def trial_cost_estimate() -> float | None:
    """What an operator trial has cost on average: the finished trials' spend."""
    from . import panel
    done = [((t.get("verdict") or {}).get("usd")) for t in panel.trials() if t.get("status") == "done"]
    done = [u for u in done if u]
    return sum(done) / len(done) if done else None


# -- what an action will do, and why it is refused: one text for both panels ------------------------------------
def aa_trial_question(name: str) -> str:
    from . import panel
    est = trial_cost_estimate()
    spent = panel.costs(days=1)["today"]["trials"]
    cost = f"about ${est:.2f} by the finished trials so far" if est else "cost unknown so far"
    return (f"queue an A/A calibration trial for {name} (the current code against itself)? {cost}; "
            f"trials today ${spent:.2f}, operator trials are not capped")


def battery_refusal(name: str) -> str:
    from . import panel
    status = panel.battery_status(name)
    if status.get("off"):
        return f"the battery is off for {name} (shaft battery on {name})"
    if not status["installed"]:
        return "the battery is not installed: no items in .supervisor/battery/"
    return ""


BATTERY_QUESTION = ("run the capability battery for {name} now? Its cost has no estimate yet (judge grading + the "
                    "instance's model per item)")


def update_question(name: str) -> tuple[str, str]:
    """(the question, or "" with why there is nothing to do)."""
    from . import version
    behind = version.instance(name).get("template_behind")
    if not behind:
        return "", f"{name} is already on the current template"
    return (f"merge {behind} template commit(s) into {name}? (queued while it is busy, run once it is idle; refused "
            "on uncommitted edits; rolled back if the test gate fails)"), ""


SLEEP_QUESTION = "start a sleep (consolidation) for {name} now? It runs up to 90 minutes on its model."
KILL_QUESTION = ("kill {name}? It is paused, and everything it is running now stops at once — a cycle, a reply, a job, "
                 "the battery, a trial replay. What it did so far is checked and committed as usual. "
                 "Resume undoes the pause.")
DELETE_QUESTION = ("delete {name}? Its folder, branch, mind, records and its rows in the shared logs are removed; an "
                   "archive is kept in .supervisor/deleted/. This cannot be undone from here.")

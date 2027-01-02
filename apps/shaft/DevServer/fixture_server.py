"""A throwaway SHAFT web service for driving the native apps without real data (apps/shaft/README.md, "Try it against a
fixture server").

It runs the real `/app/v1` (supervisor/app_api.py, web_chat, docs, comments, feedback, the push fan-out) on 127.0.0.1,
over a temporary SUP_DIR and instances folder it seeds itself, never the real `.supervisor/` or `instances/`. What it
fakes is what lies outside the web service, as supervisor/tests/test_app_api.py does:

- the tailnet: every request gets the login `tailscale serve` would add, and the host is 127.0.0.1:<port>; but a
  request of a device paired as a Mac app (platform `macos`) to /app/v1 comes as the Mac app on the server's own Mac
  does, on loopback without that header: the setup routes that only loopback may use (docs/app-api.md §18) answer it;
- the API a reply streams from: a send starts a scripted reply here (activity, an answer streamed in pieces, then the
  real `web_chat._finish`); a message containing "fail" fails as a model 502 does, "slow" streams for a minute
  (a voice message's reply: "slow" thinks for 4.5 s, "slow minute" for a minute, as the Apple Watch's slow turns do),
  "wide" answers with a 12-column table and a 400-character line of code;
- APNs: a push is written to <dir>/pushes/ with the payload supervisor/apns.py would send, and with `--simctl`
  delivered to that simulator by `xcrun simctl push`;
- the instances' live state (`web._live`, `dashboard.live_state`) and Next cycle's hint: from <dir>/state.json;
- settings: config and tool settings belong to the fixture's instances, and writes run in process;
- services: fake records start with this process's live pid; restarts change only those records. No CLI or launchd
  is called. Only docs, limits, channel, pause, resume, api on, api restart, web restart and autonomy restart are
  allowed by the command stub;
- the setup verbs behind /app/v1/setup/* (docs/app-api.md §18) the Mac app's wizard calls: `new` makes the instance's
  folders here (paused, with its first-reply marker), `config set` and `drive set` write them, `first-reply` is the real
  verb on this folder, `secrets set` keeps only the key's name in <dir>/setup.json (never its value), and `provider use`
  and `provider check` answer as the real verbs would: OpenRouter covers everything once its key was set, and is off
  with the missing key before; a check fails for a model whose name contains "fail". The drives come from a fixture
  template (<dir>/template/drive.md). Access (§18.6): `share` is the real check and setting on this folder, `browser
  install` only records a fake Chromium version in <dir>/setup.json, `tools <n> on|off <tool>` writes the instance's
  tool settings here, and `telegram token` keeps the instance's name (never the token), refusing a token without ":"
  or containing "bad"; web search reads as set once SCRAPEBADGER_API_KEY was saved. `telegram on` writes a live
  service record (never launchd); `telegram pair --json` issues a real code on this folder, and the fixture "sends" it
  to the bot PAIR_AFTER_S (3 s) later, so the wizard sees the pairing land.
- Google (§18.6–18.7): the after-setup routes keep client names and simulate consent. The fixture never contacts
  Google. The wizard runs `shaft google client|login` itself against the installed server, which a fixture run has not.
  `act -- google [address [alias [-scope …]]]` stands in for that login. Labels and calendars come from the fixture.
  The grants use the real setters, which refuse unknown labels and calendars and labels containing "Refused".

    python3 apps/shaft/DevServer/fixture_server.py serve --dir /tmp/shaft-fixture --port 8899 [--simctl <udid>] [--slow-seen 5] [--slow-comment 6] [--idle-hours 12]
    python3 apps/shaft/DevServer/fixture_server.py pair  --dir /tmp/shaft-fixture --port 8899 [--name iphone-app]
    python3 apps/shaft/DevServer/fixture_server.py act   --dir /tmp/shaft-fixture --port 8899 <what> [text]

`act` (run while `serve` runs, on the same folder; pass the same --simctl): `google [address]` (the operator's Google
account `google` signed in, as the app's local `shaft google login` would), `messenger <app> <state>`
(the state of an invented Signal or WhatsApp reader), `message <instance> [text]` and
`docedit wisp [note]` sends an example Google Docs proposal that can be applied in the fixture.
`sign <instance>` sends a request to sign a generated PDF.
`photo <instance> [instruction]` sends a photo request in From. Answer it with a photo in chat.
`talkphoto` is the same, as asked in the reply to a spoken message: with Talk open it also shows there.
`question <instance> [text]` (the instance sends you one, with a push; `choice` and `choices` the same with
single- and multiple-choice options, `confirm` with the two of an approval: with Talk open it also shows there), `chatdraft <instance> [text]` (a Google Chat draft's card with Send and Don't
send; Send "posts" it to <dir>/chat-sent.jsonl, a text containing "fail" is refused as Google would),
`mailpreview <instance>` adds replies with inline email links and trailing email cards, and lets the instance read
mail; `mailpreview-off <instance>` takes that access away,
`maildraft <instance> [text]` (an email draft's card; its Gmail is <dir>/gmail.json, where a Send lands under `sent`),
`maildraft-many <instance> [text]` (a draft with long recipient lists),
`maildraft-reply <instance> [text]` (a threaded reply),
`maildraft-gmail <instance> [html]` (edits the last draft in Gmail), `maildraft-sent` (sends it in Gmail),
`maildraft-fail` (makes the next Send be refused), `whatsappdraft <instance> [text]` (a WhatsApp draft with its Open in WhatsApp link), `state <instance> <state>` (its state in the
rail), `doc <instance> <path> [text]` (it writes a document), `long <instance> [turns]` (a chat past the 80-turn
window), `rich <instance> [turns]` (Main grows by turns with answers the size of real ones, for timing the chat
screen), `meeting ready|filed|failed [title]` (Listen finishes or fails a meeting, with its push),
`meeting processing [title]` (a meeting held at 42%), `meeting uploading [title]` (one still sending, at 71%), `meeting old <months>|<days>d [title]` (a ready one that many months, or days with a
d, back), and `meeting proposal
<instance> [name]` (that instance proposes a name for the newest ready meeting's unnamed speaker, with its push). `services busy <text>` sets the API refusal and the scheduler's waiting list (empty clears it);
`services drain-end` finishes a pending scheduler drain and changes its fake pid. `version <api> [server]` makes
GET /app/v1/version answer as a server of that API version, `version missing` as one older than the route (404), and
`version` alone the real answer again (docs/app-api.md §19). `server-restart fail [message]` makes simulated
restarts fail, `server-restart missing` returns 404, and `server-restart` restores the default.
`approval <instance> [title]` proposes inviting an example guest to an existing event and sends a push.
Approving it returns an invented calendar response.
`contact [name]` adds a business contact with a changed shared document, a draft, a held message and delivery history,
and a family contact with a note.
`map <name>` appends an invented route with three alternatives. `mapstops <name>` appends three stops.
Both use public stations between Bologna and Porretta Terme.
`contact-ended [name]` adds an expired invitation for Robin by default, with a Business plan topic.
Invite and Reinvite use an in-process mailbox at https://mailbox.example. They need the Contacts encryption venv.

`--slow-seen SECONDS` holds every "mark seen" answer that long, so leaving a chat at once cancels the request in flight.
`--slow-comment SECONDS` holds every comment write that long, as a busy instance's lock does: the composer must close at once.

The server stops if --dir disappears or after 12 hours with no request. A request or stream in progress keeps it
running. --idle-hours changes the interval. Use 0 to disable the idle timeout.

Run it from the repository root with the python the supervisor uses (3.12). Never point --dir at the real data.
"""
from __future__ import annotations

import argparse
import io
import hashlib
import json
import math
import os
import re
import runpy
import shutil
import struct
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
ME = "operator@example.com"
PAIR_AFTER_S = 3.0          # a pairing code "sent to the bot" this long after the wizard asked for it (tests shorten it)
TOPIC = os.environ.get("SHAFT_APNS_TOPIC", "")
INSTANCES = ("tundra", "wisp", "ada")
# As many as a long-lived mailbox holds, nested ones too, so the label lists in settings fold and filter as they do there.
GOOGLE_DOC_ID = "example-document"
GOOGLE_DOC_TITLE = "Example document"
GOOGLE_LABELS = [  # sorted, as the server lists them
    "Assistant", "Bank", "Bills", "Books", "Car", "Clients/Acme", "Clients/Globex", "Clients/Initech", "Conferences",
    "Family", "Friends", "Health", "Home", "Insurance", "Kids/School", "Kids/Sport", "Newsletters", "Notifications",
    "Orders", "Photos", "Projects/Alpha", "Projects/Beta", "Receipts", "Recruiting", "Refused here", "Taxes",
    "Travel", "Università", "Utilities", "Work"]
GOOGLE_CALENDARS = [{"id": ME, "title": ME, "summary": ME, "primary": True, "access": "owner"},
                    {"id": "team@group.calendar.google.com", "title": "Team", "summary": "Team", "primary": False,
                     "access": "reader"}]
FIXTURE_PRINTERS = [
    {"name": "Office_Laser", "default": True, "state": "idle", "description": "Office laser"},
    {"name": "Photo_Inkjet", "default": False, "state": "idle", "description": "Photo inkjet"},
]

MESSENGER_NAMES = {"signal": "Signal", "whatsapp": "WhatsApp"}
CONTACTS_MAILBOX = "https://mailbox.example"
MESSENGER_CHATS = {
    "signal": [{"id": "b00cb00c-0000-4000-8000-000000000001", "name": "Book club", "kind": "group", "last": "2026-12-03 14:30"},
               {"id": "1ee01ee0-0000-4000-8000-000000000002", "name": "Lee", "kind": "dm", "last": None}],
    "whatsapp": [{"id": "7a117a117a117a11", "name": "Trail group", "kind": "group", "last": "2026-12-04 10:15"},
                 {"id": "4e404e404e404e40", "name": "Ren", "kind": "dm", "last": "2026-12-01 09:00"}],
}
MESSENGER_PROBLEMS = {
    "ready": None,
    "absent": "This app is not set up on this Mac.",
    "needs-app": "Install or update SHAFT in Applications on this Mac.",
    "needs-disk-access": "Give SHAFT Full Disk Access in System Settings on this Mac.",
    "needs-keychain": "Allow Signal and choose Always Allow in the window macOS opens on this Mac.",
    "timeout": "The reader took too long to answer.",
    "failed": "The reader could not open the conversations.",
}


def _speech_tone(name, text, marker, gone, said=None):
    """A beep instead of speech, higher when the sentence has a tone (`said`: tones.Said, as the real voices take it);
    what was asked for goes to <sup>/speech.jsonl."""
    from supervisor import core

    tone = said.tone if said else None
    rate = 24000
    hertz = 660 if tone else 440
    with (core.SUP_DIR / "speech.jsonl").open("a") as f:
        f.write(json.dumps({"voice": name, "text": text, "tone": tone}) + "\n")
    pcm = struct.pack("<2400h", *(int(3600 * math.sin(2 * math.pi * hertz * i / rate)) for i in range(2400)))
    yield rate
    for _ in range(5):
        if gone():
            return
        yield pcm
        time.sleep(0.1)


def _setup_contacts_mailbox() -> None:
    from supervisor import contacts, contacts_link
    from supervisor.contacts_wire import dump

    # Load just the relay. The supervisor test package changes global paths and service defaults on import.
    tests = ROOT / "supervisor" / "tests"
    mailbox_class = runpy.run_path(str(tests / "contacts_relay.py"))["Mailbox"]
    # Use the protocol test's signing key so fixture startup needs no crypto worker.
    key = _read_json(tests / "contacts_vectors.json")["request"]

    def crypto(op, **fields):
        return contacts._link()._crypto(op, **fields)

    mailbox = mailbox_class(crypto, key["public_key"])
    mailbox.origin = CONTACTS_MAILBOX

    class Client:
        def __init__(self, host, port, *, timeout):
            if host != "mailbox.example" or port not in (None, 443):
                raise contacts_link.ContactsError("Unknown fixture mailbox")

        def request(self, method, path, body, headers):
            self.status, self.value = mailbox.dispatch(method, path, headers, body or b"")

        def getresponse(self):
            return self

        def read(self, size):
            return dump(self.value)[:size]

        def close(self):
            pass

    # Only Contacts' own requests reach the fake mailbox: every other HTTPS client keeps the real http.client.
    import http.client as real_http
    scoped = SimpleNamespace(client=SimpleNamespace(HTTPSConnection=Client, HTTPConnection=real_http.HTTPConnection,
                                                    HTTPException=real_http.HTTPException))
    mock.patch.object(contacts_link, "http", scoped).start()
    contacts.mailbox_set(CONTACTS_MAILBOX, key["seed"])


def pretend_gmail(base: Path):
    """Gmail's drafts for `act maildraft` (tests/gmail_drafts.py); any other call to Google stops here."""
    from supervisor.tests.gmail_drafts import GmailDrafts
    gmail = GmailDrafts(base / "gmail.json")

    def urlopen(req, timeout=0):
        if not req.full_url.startswith(("https://gmail.googleapis.com/gmail/v1/users/me/", "https://gmail.googleapis.com/upload/")):
            raise AssertionError("the fixture never calls Google")
        fail = base / "gmail-fail"
        gmail.fail_send = 400 if fail.exists() else None
        if gmail.fail_send and "/drafts/send" in req.full_url:
            fail.unlink()
        return gmail(req, timeout)
    return urlopen


def _fixture_base(base: Path) -> Path:
    base = base.resolve()
    real = (ROOT / ".supervisor").resolve()
    if base == ROOT or base in ROOT.parents or base == real or real in base.parents or base == (ROOT / "instances").resolve():
        raise SystemExit(f"refusing to use {base}: that is the real data")
    return base


def setup(base: Path, port: int):
    """Import the supervisor over `base` and patch what lies outside the web service. Returns the modules."""
    base = _fixture_base(base)
    (base / "sup").mkdir(parents=True, exist_ok=True)
    os.environ["SHAFT_SUPERVISOR_DIR"] = str(base / "sup")       # before the supervisor is imported: SUP_DIR follows it
    os.environ["SHAFT_WORK_MODEL"] = "none"  # The fixture has filed records and must never call a filing model.
    sys.path.insert(0, str(ROOT))
    import supervisor
    from supervisor import (actions, autonomy, calendar_proposals, channel, chatmodel, cloudllm, commitments, core, dashboard,
                            docs, jobs, messages, metrics, opconfig, planchannel, version, web, web_chat, web_config,
                            webpush, web_settings)
    from supervisor import __main__ as shaft_cli       # the real `first-reply` verb, on this folder (SUP_DIR below)
    from supervisor import setup as setup_access       # GET/POST /access answers (§18.6)
    from supervisor import allowances, cloud_format, gdoc_edit
    from supervisor import calendar as calendar_mod, google as google_mod, mail as mail_mod   # never Google here
    from supervisor import telegram as telegram_mod    # the real pairing state, on this folder (SUP_DIR above)
    from supervisor import contacts, contacts_messages, redact
    from supervisor import shortcuts as shortcuts_mod  # never this Mac's Shortcuts (the `shortcuts` CLI)
    from supervisor import apple_reminders as apple_reminders_mod
    from supervisor import remarkable as remarkable_mod
    from supervisor import printing as printing_mod    # never this Mac's CUPS printers (`lpstat` / `lp`)

    # setup can be called again in the same test process after supervisor imports are cached: move SUP_DIR and every
    # module-level path built from it at import (feedback.FILE = SUP_DIR / "feedback.jsonl"), or a second test file
    # writes into the first one's deleted folder.
    old_sup, new_sup = core.SUP_DIR.resolve(), (base / "sup").resolve()
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("supervisor."):
            continue
        for attr, value in list(vars(module).items()):
            if isinstance(value, Path) and old_sup != new_sup and (value == old_sup or old_sup in value.parents):
                mock.patch.object(module, attr, new_sup / value.relative_to(old_sup)).start()
        if hasattr(module, "SUP_DIR"):
            mock.patch.object(module, "SUP_DIR", base / "sup").start()

    from supervisor import work
    mock.patch.object(work, "MODEL", core.NO_FALLBACK).start()
    from supervisor import listen_setup
    mock.patch.object(listen_setup, "missing", return_value=None).start()   # its fake Listen worker is set up
    from supervisor import speech
    _write_json(base / "sup" / "speech.json", {"pocket": "fixture", "zonos": "fixture"})
    offered = ("server:pocket:giovanni", "server:zonos:giovanni", "server:zonos:rupert")
    mock.patch.object(speech, "CATALOGUE", {voice: speech.CATALOGUE[voice] for voice in offered}).start()
    (base / "zonos" / "gguf").mkdir(parents=True, exist_ok=True)
    (base / "zonos" / "gguf" / "steer.gguf").touch()               # what lets a ZONOS voice express emotion
    mock.patch.object(speech, "ZONOS", base / "zonos").start()
    for engine in ("pocket", "zonos"):
        mock.patch.object(speech.MANAGERS[engine], "stream", _speech_tone).start()
    mock.patch.object(version, "SERVICES", base / "sup" / "services").start()
    mock.patch.object(core, "SETTINGS_FILE", base / "sup" / "settings.env").start()
    from supervisor import gchat
    from supervisor import google as google_errors

    def chat_send(acct, space_id, text, request_id):   # never Google: the message lands in <dir>/chat-sent.jsonl
        if "fail" in text:
            raise google_errors.ApiError(403, "PERMISSION_DENIED: the fixture's Chat refused this message")
        with (base / "chat-sent.jsonl").open("a") as f:
            f.write(json.dumps({"space": space_id, "text": text, "request_id": request_id}) + "\n")
        return {"name": f"spaces/{space_id}/messages/{request_id}"}
    mock.patch.object(gchat, "send", chat_send).start()

    inst = base / "instances"
    template = base / "template"
    template.mkdir(exist_ok=True)
    if not (template / "drive.md").exists():
        (template / "drive.md").write_text(TEMPLATE_DRIVE)

    def make_instance(name: str) -> Path:
        root = inst / name
        for d in ("shaft", ".git", "notes/docs", "inbox"):
            (root / d).mkdir(parents=True, exist_ok=True)
        config = root / "config.env"
        if not config.exists():
            config.write_text(f'LLM_MODEL="{cloudllm.CLOUD_MODELS[0]}"\nLLM_BASE_URL="broker"\n'
                              'LLM_REASONING_EFFORT="medium"\nWAKE_INTERVAL_MINUTES="5"\nOPERATOR_NAME="Operator"\n')
        choices = root / "shaft" / "config.py"
        if not choices.exists():
            choices.write_text('CHOICES = {"LLM_REASONING_EFFORT": ("low", "medium", "high", "xhigh", "max", "ultra")}\n')
        return root

    for name in INSTANCES:
        make_instance(name)

    def names() -> list[str]:
        """The seeded instances, then those the setup wizard created here (`new`)."""
        made = sorted(d.name for d in inst.iterdir() if d.name not in INSTANCES and (d / "shaft").is_dir())
        return [*INSTANCES, *made]
    for name in ("api", "scheduler", "web"):        # web: the release GET /app/v1/version names (serve records its own)
        if not (base / "sup" / "services" / f"{name}.json").exists():
            _service_record(base, name, os.getpid())
    apns = _stub_apns(base)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    real_respond = web.respond

    from supervisor import mac_commands
    mock.patch.object(mac_commands, "machine", return_value="0" * 64).start()
    mock.patch.object(web, "LOCAL", True).start()     # the Mac app's loopback path (SHAFT_WEB_LOCAL=on), on this port
    mock.patch.object(web, "local_hosts", return_value=hosts).start()

    def mac_app(req) -> bool:
        """A request of a device paired as the Mac app, to /app/v1: it comes on loopback, as on the server's own Mac."""
        _, _, cred = (req.headers.get("authorization") or "").partition(" ")
        dev = cred.strip().partition(".")[0]
        if re.match(r"/app/v1/mac-commands/(on|grants|work|answer)(\?|$)", req.path):
            return False                               # commands on another Mac: the app stands for one here
        return req.path.startswith("/app/v1/") and (web.devices().get(dev) or {}).get("platform") == "macos"

    def respond(req):                                  # what `tailscale serve` adds to every request
        if not mac_app(req):
            req.headers = {**req.headers, "tailscale-user-login": ME}
        # Fixture meetings live in the temporary supervisor directory. Both meeting DELETE routes use the real API.
        response = real_respond(req)
        # `act version`: answer as an older server would (§19), once the real route has checked the device.
        old = _read_json(base / "version.json")
        if old and response.status == 200 and req.path.split("?")[0] == "/app/v1/version":
            from supervisor import app_api
            if old.get("missing"):
                return app_api.error(404, "not_found", f"Nothing at {req.path}.")
            return app_api._json(200, {"server": old.get("server", "v0.0.1"), "api": old["api"]})
        # Request the fake reader only after the real route has authenticated and queued the draft.
        drafted = re.fullmatch(r"/app/v1/contacts/([0-9a-f]{16})/messages/[0-9a-f]{16}/draft", req.path)
        if response.status == 200 and drafted:
            try:
                contacts_messages.read_pending(drafted[1])
            except contacts.Refused:
                pass
        return response

    setup_state = base / "setup.json"            # the key names set (never their values) and the provider in use
    from supervisor import app_api
    # The instances `new` finished (the real check reads the mind store's creation commit, which the fake `new` makes
    # no git store for): a retry of the wizard finishes those, and refuses one `new` left halfway.
    # The models `provider use` configured (faked below, never in .env): accepted as the real verb's would be once the
    # services restarted on them.
    real_base_url_for = opconfig.base_url_for
    mock.patch.object(opconfig, "base_url_for", side_effect=lambda model: "broker" if model in (
        _read_json(setup_state).get("provider") or {}).get("models", []) else real_base_url_for(model)).start()
    mock.patch.object(app_api, "_unfinished", side_effect=lambda name: None if name in _read_json(setup_state).get(
        "created", []) else "its memory store was never made").start()

    reminders_permission = base / "apple-reminders-ready"
    reminder_lists = [
        {"id": "list-shopping", "title": "Shopping", "account": "iCloud", "writable": True, "default": True, "open": 3},
        {"id": "list-family", "title": "Family (shared)", "account": "iCloud", "writable": True, "default": False, "open": 5},
        {"id": "list-work", "title": "Work", "account": "Exchange", "writable": True, "default": False, "open": 2},
    ]

    def reminders_state():
        return "ready" if reminders_permission.exists() else "needs-reminders"

    def reminders_lists():
        if reminders_state() != "ready":
            raise apple_reminders_mod.ReaderError("needs-reminders", "Allow Apple Reminders")
        return [dict(row) for row in reminder_lists]

    def allow_reminders(req):
        reminders_permission.touch()
        return app_api._said("Apple Reminders ready")

    def messenger_state(app):
        return _read_json(base / "messengers.json").get(app, "ready")

    def messenger_access(name):
        grants = _read_json(inst / name / "messenger-fixture.json")
        rows = []
        for app, title in MESSENGER_NAMES.items():
            state, held = messenger_state(app), grants.get(app, {})
            rows.append({"app": app, "name": title, "state": state, "problem": MESSENGER_PROBLEMS[state],
                         "all": "--all" in held,
                         "chats": [{"id": cid, "name": label} for cid, label in held.items() if cid != "--all"]})
        return rows

    def messenger_chats(req, app):
        if problem := MESSENGER_PROBLEMS[messenger_state(app)]:
            raise app_api.Refusal(409, "refused", problem)
        return app_api._json(200, {"app": app, "chats": MESSENGER_CHATS[app]})

    def allow_signal(req):
        if messenger_state("signal") != "needs-keychain":
            return app_api._said("nothing to allow")
        # A fixture has no Keychain prompt. Set ready with act when the operator would choose Always Allow.
        return app_api._said("macOS is asking on the Mac that runs SHAFT: choose Always Allow")

    def messenger_grant(name, action, app, what):
        path = inst / name / "messenger-fixture.json"
        with core.messenger_lock(name):
            grants = _read_json(path)
            held = grants.setdefault(app, {})
            if action == "grant":
                if problem := MESSENGER_PROBLEMS[messenger_state(app)]:
                    return False, problem
                label = "Every conversation" if what == "--all" else next(
                    (c["name"] for c in MESSENGER_CHATS[app] if c["id"] == what), None)
                if label is None:
                    return False, "No such conversation."
                held[what] = label
            elif what not in held:
                return False, "No such messenger grant."
            else:
                del held[what]
            _write_json(path, grants)
        return True, f"{name}: messenger {action} {app}/{what}"

    restart_lock = threading.Lock()
    restart = {"pid": os.getpid(), "state": "idle", "at": None, "error": None, "stale": []}

    def server_restart(req):
        control = _read_json(base / "server-restart.json")
        if control.get("missing"):
            return app_api.error(404, "not_found", f"Nothing at {req.path}.")
        with restart_lock:
            if req.method == "POST":
                if restart["state"] == "running":
                    return app_api.error(409, "restarting", "A server restart is already running.")
                restart.update(state="running", at=app_api.stamp(time.time()), error=None)
            elif restart["state"] == "running":
                if failure := control.get("error"):
                    restart.update(state="failed", error=failure)
                else:
                    restart.update(state="done", pid=restart["pid"] + 1)
            return app_api._json(200, restart)

    started = datetime.now().astimezone()
    heartbeat_bars = [5, 1, 0, 0, 1, 5, 7, 0, 1, 3, 3, 3, 3, 7, 5, 10, 6, 4, 1, 0, 2, 2, 2, 3]
    heartbeat_plan = {
        "provider": "Codex",
        "windows": [
            {"name": "5 hours", "window_mins": 300, "used_percent": 38.0, "resets_at": started.timestamp() + 2 * 3600},
            {"name": "week", "window_mins": 10080, "used_percent": 61.0, "resets_at": started.timestamp() + 3 * 86400},
        ],
    }

    def heartbeat(req):
        hour = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
        rows = []
        for index, name in enumerate(names(), 1):
            if core.paused_alone(name):
                continue
            inputs = [bar * (1_250_000 // index) for bar in heartbeat_bars] if name in INSTANCES else [0] * 24
            day = sum(inputs)
            rows.append({
                "name": name,
                "last_cycle": (started - timedelta(minutes=5 * index)).isoformat(timespec="seconds") if day else None,
                "cycles_24h": 52 // index if day else 0,
                "interval_s": 1098 * index if day else None,
                "windows": [{"hours": hours, "input_tokens": count, "cached_tokens": count * 9 // 10,
                             "output_tokens": count // 330} for hours, count in ((1, inputs[-1]), (24, day), (168, day * 7))],
                "hourly": [{"hour": datetime.fromtimestamp(hour.timestamp() + (offset - 23) * 3600)
                                             .strftime("%Y-%m-%dT%H"),
                            "input_tokens": count, "output_tokens": count // 330}
                           for offset, count in enumerate(inputs)],
                "plan": heartbeat_plan if name == "tundra" else None,
            })
        return app_api._etagged(req, {"instances": rows})

    calendar_lock = threading.Lock()
    calendar_threads = {}
    muted_series = set()

    def calendar_events():
        from supervisor import calendar_view

        now = datetime.now().astimezone().replace(second=0, microsecond=0)
        today = now.date()

        def event(event_id, title, start, end, calendar="Primary", calendar_id=ME, color="#4285f4", **fields):
            point = "dateTime" if isinstance(start, datetime) else "date"
            row = calendar_view._row("example", ME, dict(id=calendar_id, title=calendar, color=color),
                                     dict(id=event_id, summary=title, start={point: start.isoformat()},
                                          end={point: end.isoformat()}, **fields))
            del row["series"]
            return dict(row, muted=False, thread_id=None, meeting_id=None)

        def guest(name, status, **fields):
            return dict(displayName=name, email=f"{name.lower().replace(' ', '.')}@example.com",
                        responseStatus=status, **fields)

        coordinator = guest("Ann Rivera", "accepted", organizer=True)
        operator = dict(displayName="Robin Ellis", email=ME, self=True, responseStatus="accepted")
        weekly_guests = [coordinator, operator, guest("Bob Mercer", "tentative", optional=True),
                         guest("Casey Lane", "needsAction"), guest("Drew Sutton", "declined"),
                         guest("Ellis Ford", "unknown"),
                         dict(displayName="Room 2", email="room2@example.com", resource=True)]
        planner = guest("June Calder", "accepted", organizer=True)
        planning_guests = [planner, dict(operator, responseStatus="tentative")]
        planning_guests += [guest(f"{first} {last}", "accepted" if last == "Bell" else "needsAction")
                            for first in ("Avery", "Blair", "Cameron", "Devon", "Emery", "Frankie", "Gray", "Harper")
                            for last in ("Bell", "Hale", "Park", "Reed")]
        planning_description = (
            '<p>We will use this call to agree on the order of work for the spring program. Read the '
            '<a href="https://example.com/planning/brief">planning brief</a> first and bring one proposed date, '
            'one dependency and one question for the group.</p>'
            '<p>We have an hour together. We will spend the first ten minutes on decisions from the previous call, '
            'the next thirty minutes on the work below and the last twenty minutes on owners and dates. '
            'If you need to leave early, add your input to the brief before the call.</p>'
            '<ul>'
            '<li>Review the venues. Check the proposed dates against the room calendar and confirm which rooms '
            'have step-free access, microphones and space for a remote presenter. Bring a second date for any room '
            'that cannot be held through Friday.</li>'
            '<li>Agree on a deadline for the program. List the decisions the editorial group needs before it can '
            'send the draft for review. Include time for checking the schedule against the venue hours and for '
            'getting updated speaker biographies.</li>'
            '<li>Check staffing for registration, the help desk and the afternoon sessions. Pair each lead with '
            'someone who can cover their break, and mark the shifts that still need volunteers. Use the '
            '<a href="https://example.com/planning/roster">draft roster</a> to flag overlaps.</li>'
            '<li>Decide when to send the first note to participants. Confirm the contact address and the dates '
            'that belong in the message. Keep the travel details in a separate note until the venue confirms '
            'the rooms and the group has reviewed the accessibility information.</li>'
            '<li>Review the equipment list with the people who will open and close each room. Identify who can '
            'pick up the spare cables and batteries, who will test the remote audio and where the written '
            'instructions will be kept during the program.</li>'
            '</ul>'
            '<p>Record each decision in the <a href="https://example.com/planning/notes">shared notes</a> with '
            'an owner and a date. If a date depends on a reply we are still waiting for, record when we will ask '
            'again and who will follow up. Leave time to read the decisions back to the group before we close.</p>'
            '<p>After the call, the lead for each item should review the notes and make corrections by noon '
            'the next day. We will use the corrected notes to update the schedule, check the remaining open '
            'questions and prepare the next meeting. If you have a conflict with an assigned date, add a '
            'suggested replacement and let the other people assigned to that item know.</p>'
        )
        rows = [
            event("retreat", "Team retreat", today, today + timedelta(days=2),
                  calendar="Team", calendar_id=GOOGLE_CALENDARS[1]["id"], color="#34a853",
                  location="Willow Conference Center", description="Two days of team planning and workshops."),
            event("weekly", "Weekly sync", now + timedelta(hours=1), now + timedelta(hours=2),
                  recurringEventId="weekly", location="Room 2", organizer=coordinator, attendees=weekly_guests,
                  hangoutLink="https://meet.google.com/abc-defg-hij",
                  description='<p>Review last week and agree on owners. Bring the '
                              '<a href="https://example.com/weekly/agenda">agenda</a>.</p>',
                  attachments=[dict(title="Weekly notes", fileUrl="https://example.com/weekly/notes")],
                  htmlLink="https://www.google.com/calendar/event?eid=fixture"),
            event("join", "Planning call", now + timedelta(hours=3), now + timedelta(hours=4),
                  organizer=planner, attendees=planning_guests,
                  hangoutLink="https://us02web.zoom.us/j/81234567890?pwd=invented",
                  description=planning_description,
                  location="North entrance of the Willow Conference Center, second floor, past the reception desk "
                           "and through the glass doors to the Cedar room. The elevator is beside the west stairs. "
                           "Check in at reception for a visitor badge and ask for the spring program planning group."),
            event("transcript", "Quarterly planning", now - timedelta(hours=1), now - timedelta(minutes=30)),
        ]
        return sorted(rows, key=lambda row: row["start"])

    def event_thread(req, n, event):
        key = (n, event["event_id"])
        cid = calendar_threads.get(key)
        if cid and (chat := web_chat.load(cid)) and chat["state"] != "ended":
            return cid, False
        chat = web_chat.new_thread(n, app_api._login(req), title=event["title"])
        calendar_threads[key] = chat["id"]
        return chat["id"], True

    def calendar_listing(req, n):
        today = date.today()
        try:
            start = req.query.get("from", today.isoformat())
            finish = req.query.get("to", (today + timedelta(days=13)).isoformat())
            if not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) for day in (start, finish)):
                raise ValueError
            first, last = date.fromisoformat(start), date.fromisoformat(finish)
            if not 0 <= (last - first).days < 62:
                raise ValueError
        except ValueError:
            raise app_api.Refusal(400, "bad_request", "Choose an inclusive date range of up to 62 days.") from None
        from supervisor import meetings
        with calendar_lock:
            events = []
            for event in calendar_events():
                start_day = date.fromisoformat(event["start"][:10])
                end_day = date.fromisoformat(event["end"][:10])
                if start_day > last or (end_day <= first if event["all_day"] else end_day < first):
                    continue
                key = (n, event["event_id"])
                event["muted"] = key in muted_series
                if event["recurring"] and not event["muted"]:
                    event["thread_id"], _ = event_thread(req, n, event)
                elif cid := calendar_threads.get(key):
                    chat = web_chat.load(cid)
                    if chat and chat["state"] != "ended":
                        event["thread_id"] = cid
                if event["event_id"] == "transcript":
                    ready = [row for row in meetings.list_meetings() if row["state"] == "ready"]
                    if not ready:
                        _act_meeting(base, ["ready", event["title"]])
                        ready = [row for row in meetings.list_meetings() if row["state"] == "ready"]
                    event["meeting_id"] = ready[0]["id"]
                events.append(event)

        proposals = []
        pending, _ = calendar_proposals.review_rows(calendar_proposals.listing())
        for row in pending:
            after = {**row["before"], **row["request"]["body"]}
            start, end = after.get("start", {}), after.get("end", {})
            starts = start.get("dateTime") or start.get("date")
            ends = end.get("dateTime") or end.get("date")
            if starts and ends and first <= date.fromisoformat(starts[:10]) <= last:
                approval = calendar_proposals.view(row)
                proposals.append({**{key: approval[key] for key in ("id", "instance", "headline", "title", "calendar")},
                                  "start": starts, "end": ends, "all_day": "date" in start})
        return app_api._json(200, {"from": first.isoformat(), "to": last.isoformat(), "accounts": 1,
                                   "events": events, "proposals": proposals, "problems": []})

    def calendar_action(req, n, action):
        body = app_api._body(req)
        event = next((row for row in calendar_events()
                      if all(row[field] == body.get(field) for field in ("account", "calendar_id", "event_id"))), None)
        if event is None:
            raise app_api.Refusal(404, "not_found", "Calendar event not found.")
        flag = "prepare" if action == "thread" else "muted"
        if not isinstance(body.get(flag), bool):
            raise app_api.Refusal(400, "bad_request", f"{flag} must be a boolean.")
        with calendar_lock:
            if action == "thread":
                cid, opened = event_thread(req, n, event)
                return app_api._json(200, {"thread_id": cid, "title": event["title"], "opened": opened,
                                           "prepared": body["prepare"]})
            if not event["recurring"]:
                raise app_api.Refusal(409, "refused", "Only recurring events can be muted.")
            key = (n, event["event_id"])
            if body["muted"]:
                muted_series.add(key)
            else:
                muted_series.discard(key)
            return app_api._json(200, {"muted": body["muted"]})

    # Keep the real dispatcher's device and verb checks for the faked actions.
    key_name_re = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")
    header_token_re = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
    host_label_re = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    keys_lock = threading.Lock()
    code_sent_at: dict[tuple[str, str], float] = {}
    keys_store: dict[str, dict[str, dict]] = {
        "tundra": {
            "drive": {
                "name": "drive", "kind": "google", "hosts": ["docs.googleapis.com", "www.googleapis.com"],
                "header": "Authorization", "scheme": "Bearer", "address": "assistant@example.com",
                "created": "2026-10-19T17:43:55",
            },
            "github": {
                "name": "github", "kind": "key", "hosts": ["api.github.com"],
                "header": "Authorization", "scheme": "Bearer", "address": None,
                "created": "2026-12-19T11:51:32",
            },
            "lightbulb": {
                "name": "lightbulb", "kind": "login", "hosts": [], "address": None,
                "login": {
                    "state": "waiting", "needs": ["username"], "uses": ["user name, as typed"],
                    "digest": "0123456789abcdef0123456789abcdef", "hosts": ["api.lightbulb.example"],
                    "code": {"sends": True, "sent": False},
                },
            },
            "petshop": {
                "name": "petshop", "kind": "login", "hosts": [], "address": None,
                "login": {
                    "state": "waiting", "needs": ["username", "password"],
                    "uses": ["user name, as typed, in the form field “username”",
                             "password, MD5, in the form field “password”"],
                    "digest": "0123456789abcdef0123456789abcdef", "hosts": ["api.petshop.example"],
                    "url": "https://api.petshop.example/user/login", "problem": None,
                },
            },
            "roverbot": {
                "name": "roverbot", "kind": "login", "hosts": [], "address": None,
                "login": {
                    "state": "waiting", "needs": ["username", "password"],
                    "uses": ["user name, as typed", "password, as typed"],
                    "digest": "0123456789abcdef0123456789abcdef", "hosts": ["api.example.com"],
                    "url": "https://api.example.com/login", "problem": None,
                    "cloud": {
                        "servers": ["mqtt.example.com:8883"],
                        "wire": ["GET https://api.example.com/v1/devices", "with Authorization: ‹token›",
                                 "publishes to rover/‹device›/request", "listens to rover/‹device›/reply"],
                        "actions": [
                            {"name": "status", "kind": "read", "about": "State and battery",
                             "sends": '{"method": "get_status"}', "unsure": False},
                            {"name": "report", "kind": "read", "about": "Latest report",
                             "sends": '{"method": "report"}', "unsure": True},
                            {"name": "dock", "kind": "command", "about": "Return to the dock",
                             "sends": '{"method": "dock"}', "unsure": False},
                        ],
                        "devices": [], "commands": False,
                    },
                },
            },
            "sitter": {
                "name": "sitter", "kind": "account", "hosts": ["sitter.example"],
                "address": "operator@example.com", "created": "2026-12-28T16:20:00",
                "account": {"state": "used"},
            },
        },
    }
    # Kept outside keys_store so listing keys can never include an account password.
    account_passwords: dict[tuple[str, str], str] = {
        ("tundra", "sitter"): "Ex4mple-S1tter!9876",
    }

    def printable_ascii(text: str) -> bool:
        return all(0x20 <= ord(ch) <= 0x7e for ch in text)

    def normalize_key_host(raw) -> str:
        if not isinstance(raw, str):
            raise app_api.Refusal(400, "bad_request", "Every host must be a valid hostname or URL.")
        text = raw.strip()
        if not text:
            raise app_api.Refusal(400, "bad_request", "Every host must be a valid hostname or URL.")
        if "://" in text:
            parsed = urlsplit(text)
            host = parsed.hostname or ""
        else:
            if any(ch in text for ch in "/:?#@") or not printable_ascii(text) or any(ch.isspace() for ch in text):
                raise app_api.Refusal(400, "bad_request", "Every host must be a valid hostname or URL.")
            host = text
        host = host.lower().rstrip(".")
        if not host or len(host) > 253 or not all(host_label_re.match(label) for label in host.split(".")):
            raise app_api.Refusal(400, "bad_request", "Every host must be a valid hostname or URL.")
        return host

    def keys_payload(n: str) -> dict:
        rows = [dict(row, hosts=list(row["hosts"])) for _, row in sorted(keys_store.get(n, {}).items())]
        return {"keys": rows}

    def instance_keys_route(req, n):
        if req.method == "GET":
            with keys_lock:
                return app_api._json(200, keys_payload(n))
        body = app_api._body(req)
        key_name = body.get("name")
        if not isinstance(key_name, str) or not key_name_re.match(key_name):
            raise app_api.Refusal(400, "bad_request",
                                  "Key name must start with a lowercase letter and use only a-z, 0-9, _ or -.")
        raw_value = body.get("value")
        if not isinstance(raw_value, str):
            raise app_api.Refusal(400, "bad_request", "Key value must be a non-empty single line of printable ASCII.")
        trimmed_value = raw_value.strip()
        if not trimmed_value or not printable_ascii(trimmed_value):
            raise app_api.Refusal(400, "bad_request", "Key value must be a non-empty single line of printable ASCII.")
        raw_hosts = body.get("hosts")
        if not isinstance(raw_hosts, list) or not raw_hosts:
            raise app_api.Refusal(400, "bad_request", "List at least one valid host.")
        hosts = list(dict.fromkeys(normalize_key_host(item) for item in raw_hosts))
        header = body.get("header", "Authorization")
        if not isinstance(header, str) or not header_token_re.match(header):
            raise app_api.Refusal(400, "bad_request", "Header must be a valid HTTP header name.")
        scheme = body.get("scheme", "Bearer")
        if not isinstance(scheme, str) or not printable_ascii(scheme):
            raise app_api.Refusal(400, "bad_request", "Scheme must be printable ASCII without line breaks.")
        replace = body.get("replace", False)
        if not isinstance(replace, bool):
            raise app_api.Refusal(400, "bad_request", "replace must be a boolean.")
        with keys_lock:
            bucket = keys_store.setdefault(n, {})
            existing = bucket.get(key_name)
            if existing is not None:
                if existing["kind"] == "google":
                    raise app_api.Refusal(409, "refused",
                                          f"{key_name} holds a Google login and cannot be replaced here.")
                if existing["kind"] == "login":
                    raise app_api.Refusal(409, "refused", "Fill in this login instead of replacing it.")
                if existing["kind"] == "account":
                    raise app_api.Refusal(409, "refused",
                                          f"{key_name} holds an account and cannot be replaced here.")
                if not replace:
                    raise app_api.Refusal(409, "exists", f"A key named {key_name} already exists.")
            bucket[key_name] = {
                "name": key_name, "kind": "key", "hosts": hosts, "header": header, "scheme": scheme,
                "address": None, "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            }
            return app_api._json(200, keys_payload(n))

    def find_fixture_devices(cloud):
        allowed = {device["id"] for device in cloud["devices"] if device["allowed"]}
        cloud["devices"] = [
            {"id": device_id, "name": label, "allowed": device_id in allowed}
            for device_id, label in (("abc", "Kitchen robot"), ("xyz", "Hall robot"))
        ]

    def fill_instance_login_route(req, n):
        body = app_api._body(req)
        name, digest = body.get("name"), body.get("digest")
        username, password = body.get("username", ""), body.get("password", "")
        cloud_acknowledged = body.get("cloud", False)
        if (set(body) - {"name", "username", "password", "digest", "cloud"}
                or not isinstance(name, str) or not key_name_re.fullmatch(name)
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{32}", digest)
                or not isinstance(cloud_acknowledged, bool)
                or not isinstance(username, str) or not isinstance(password, str)):
            raise app_api.Refusal(400, "bad_request", "A login takes name, digest, username, password and optional boolean cloud.")
        username = username.strip()
        with keys_lock:
            row = keys_store.get(n, {}).get(name)
            if row is None or row["kind"] != "login":
                raise app_api.Refusal(404, "not_found", f"No login named {name}.")
            login = row["login"]
            cloud = login.get("cloud")
            if cloud is not None and not cloud_acknowledged:
                raise app_api.Refusal(
                    409, "refused",
                    "This login is for cloud devices: update the SHAFT app to read what it does before you approve it.",
                )
            if digest != login["digest"]:
                raise app_api.Refusal(409, "changed", "What this login asks for has changed. Look at it again.")
            if login["state"] == "waiting" and (
                ("username" in login["needs"] and not username) or ("password" in login["needs"] and not password)
            ):
                message = ("A user name and password are required." if "password" in login["needs"]
                           else "A user name is required.")
                raise app_api.Refusal(400, "bad_request", message)
            row["address"] = username or row["address"]
            if code := login.get("code"):
                code["sent"] = code["sends"]
                if code["sent"]:
                    code_sent_at[n, name] = time.monotonic()
                login.update(state="code", problem=None)
                return app_api._json(200, keys_payload(n))
            refused = password == "wrong" or (not password and login["state"] == "failed")
            login.update(state="failed" if refused else "ready",
                         problem="The service refused the sign-in." if refused else None)
            if not refused and cloud is not None:
                find_fixture_devices(cloud)
            return app_api._json(200, keys_payload(n))

    def instance_login_code_route(req, n):
        body = app_api._body(req)
        name, entered = body.get("name"), body.get("code")
        if (set(body) - {"name", "code"} or not isinstance(name, str) or not key_name_re.fullmatch(name)
                or ("code" in body and (not isinstance(entered, str) or not entered.strip()))):
            raise app_api.Refusal(400, "bad_request", "Send a login name and an optional code.")
        with keys_lock:
            login = keys_store.get(n, {}).get(name, {}).get("login")
            if login is None:
                raise app_api.Refusal(404, "not_found", f"No login named {name}.")
            code = login.get("code")
            if code is None or login["state"] != "code":
                raise app_api.Refusal(409, "changed", "This sign-in no longer asks for a code.")
            if entered is not None:
                if entered == "000000":
                    login["problem"] = "The service refused the code."
                else:
                    login.update(state="ready", problem=None)
                    code["sent"] = False
                    if cloud := login.get("cloud"):
                        find_fixture_devices(cloud)
            else:
                if not code["sends"]:
                    raise app_api.Refusal(409, "refused", "This service does not send codes.")
                now = time.monotonic()
                last_sent = code_sent_at.get((n, name))
                if last_sent is not None and now - last_sent < 60:
                    payload = dict(keys_payload(n), warning="Wait a minute before asking for another code.")
                    return app_api._json(200, payload)
                code_sent_at[n, name] = now
                code["sent"] = True
                login["problem"] = None
            return app_api._json(200, keys_payload(n))

    def instance_devices_route(req, n):
        body = app_api._body(req)
        name = body.get("name")
        if not isinstance(name, str) or not key_name_re.fullmatch(name):
            raise app_api.Refusal(400, "bad_request", "A valid key name is required.")
        find = set(body) == {"name"}
        digest, ids, commands = body.get("digest"), body.get("devices"), body.get("commands")
        if not find and (
            set(body) != {"name", "digest", "devices", "commands"}
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{32}", digest)
            or not isinstance(ids, list) or len(ids) > cloud_format.DEVICES_MAX
            or not all(cloud_format.device_id(device) for device in ids) or type(commands) is not bool
        ):
            raise app_api.Refusal(400, "bad_request", "Devices take name, digest, a list of device ids and a boolean commands.")
        with keys_lock:
            login = keys_store.get(n, {}).get(name, {}).get("login", {})
            cloud = login.get("cloud")
            if cloud is None or login["state"] in {"waiting", "code"}:
                raise app_api.Refusal(404, "not_found", f"No approved cloud login named {name}.")
            if find:
                if login["state"] == "ready":
                    find_fixture_devices(cloud)
                payload = keys_payload(n)
                if login["state"] == "failed":
                    payload["warning"] = login["problem"]
                return app_api._json(200, payload)
            if digest != login["digest"] or login["state"] == "changed":
                raise app_api.Refusal(409, "changed", "What this login asks for has changed. Look at it again.")
            if unknown := set(ids) - {device["id"] for device in cloud["devices"]}:
                raise app_api.Refusal(400, "bad_request", f"no device {min(unknown)} on this account")
            cloud["commands"] = commands
            for device in cloud["devices"]:
                device["allowed"] = device["id"] in ids
            return app_api._json(200, keys_payload(n))

    def reveal_instance_account_route(req, n):
        body = app_api._body(req)
        key_name = body.get("name")
        if set(body) != {"name"} or not isinstance(key_name, str) or not key_name_re.fullmatch(key_name):
            raise app_api.Refusal(400, "bad_request", "A valid account name is required.")
        with keys_lock:
            row = keys_store.get(n, {}).get(key_name)
            password = account_passwords.get((n, key_name))
            if row is None or row["kind"] != "account" or password is None:
                raise app_api.Refusal(404, "not_found", f"No account named {key_name}.")
            return app_api._json(200, {
                "name": row["name"],
                "username": row.get("address") or "",
                "password": password,
            })

    def change_instance_account_route(req, n):
        body = app_api._body(req)
        key_name = body.get("name")
        if (set(body) - {"name", "username", "password"}
                or not isinstance(key_name, str) or not key_name_re.fullmatch(key_name)):
            raise app_api.Refusal(400, "bad_request",
                                  "An account change takes name, optional username and optional password.")
        raw_username = body.get("username")
        raw_password = body.get("password")
        if raw_username is not None and not isinstance(raw_username, str):
            raise app_api.Refusal(400, "bad_request", "User name must be one printable line.")
        if raw_password is not None and not isinstance(raw_password, str):
            raise app_api.Refusal(400, "bad_request", "Password must be one printable line.")
        username = (raw_username or "").strip()
        if username and (len(username) > 254 or any(not ch.isprintable() or ch in "\r\n" for ch in username)):
            raise app_api.Refusal(400, "bad_request", "User name must be one printable line, up to 254 characters.")
        password = raw_password or ""
        if password and (len(password) > 256 or any(not ch.isprintable() or ch in "\r\n" for ch in password)):
            raise app_api.Refusal(400, "bad_request", "Password must be one printable line.")
        with keys_lock:
            row = keys_store.get(n, {}).get(key_name)
            if row is None or row["kind"] != "account":
                raise app_api.Refusal(404, "not_found", f"No account named {key_name}.")
            if username:
                row["address"] = username
            if password:
                account_passwords[n, key_name] = password
            row["account"] = {"state": "registered"}
            return app_api._json(200, keys_payload(n))

    def delete_instance_key_route(req, n):
        body = app_api._body(req)
        key_name = body.get("name")
        if not isinstance(key_name, str) or not key_name:
            raise app_api.Refusal(400, "bad_request", "Key name must be a non-empty string.")
        with keys_lock:
            bucket = keys_store.get(n, {})
            if key_name not in bucket:
                raise app_api.Refusal(404, "not_found", f"No key named {key_name}.")
            del bucket[key_name]
            account_passwords.pop((n, key_name), None)
            return app_api._json(200, keys_payload(n))

    order_id_re = re.compile(r"^o[1-9][0-9]*$")
    order_max_text = 1000
    order_max_orders = 40
    orders_lock = threading.Lock()
    orders_store: dict[str, dict] = {
        "tundra": {
            "orders": [
                {
                    "id": "o28",
                    "text": "Never send email to external recipients without my confirmation first.",
                    "by": "operator",
                    "added_at": app_api.stamp((started - timedelta(days=12)).timestamp()),
                    "refusals": 2,
                    "dropped_at": None,
                    "dropped_by": None,
                    "asked": "",
                    "replaced_by": None,
                },
                {
                    "id": "o31",
                    "text": "Keep weekly summaries under one page and list open blockers first.",
                    "by": "instance",
                    "added_at": app_api.stamp((started - timedelta(days=4)).timestamp()),
                    "refusals": 0,
                    "dropped_at": None,
                    "dropped_by": None,
                    "asked": "",
                    "replaced_by": None,
                },
            ],
            "dropped": [
                {
                    "id": "o30",
                    "text": "Ask before opening a new thread for calendar events.",
                    "by": "operator",
                    "added_at": app_api.stamp((started - timedelta(days=18)).timestamp()),
                    "refusals": 1,
                    "dropped_at": app_api.stamp((started - timedelta(days=1)).timestamp()),
                    "dropped_by": "instance",
                    "asked": "Stop asking me before opening threads for calendar events.",
                    "replaced_by": None,
                },
                {
                    "id": "o29",
                    "text": "Write weekly summaries on Monday morning.",
                    "by": "operator",
                    "added_at": app_api.stamp((started - timedelta(days=25)).timestamp()),
                    "refusals": 0,
                    "dropped_at": app_api.stamp((started - timedelta(days=4)).timestamp()),
                    "dropped_by": "operator",
                    "asked": "",
                    "replaced_by": "o31",
                },
            ],
            "next_id": 32,
        },
    }

    def orders_bucket(n: str) -> dict:
        return orders_store.setdefault(n, {"orders": [], "dropped": [], "next_id": 1})

    def orders_payload(n: str) -> dict:
        bucket = orders_store.get(n)
        active = [dict(row) for row in bucket["orders"]] if bucket else []
        dropped = [dict(row) for row in bucket["dropped"][:20]] if bucket else []
        return {
            "orders": active,
            "dropped": dropped,
            "max_text": order_max_text,
            "max_orders": order_max_orders,
        }

    def instance_orders_route(req, n):
        if req.method == "GET":
            with orders_lock:
                return app_api._json(200, orders_payload(n))
        body = app_api._body(req)
        unknown = set(body) - {"text"}
        if unknown:
            raise app_api.Refusal(400, "bad_request", "Only text may be sent.")
        raw_text = body.get("text")
        if not isinstance(raw_text, str):
            raise app_api.Refusal(400, "bad_request", "Order text must be a string.")
        cleaned = raw_text.strip()
        if not cleaned:
            raise app_api.Refusal(400, "bad_request", "Order text cannot be empty.")
        if len(raw_text) > order_max_text:
            raise app_api.Refusal(400, "bad_request", f"Order text must be at most {order_max_text} characters.")
        with orders_lock:
            bucket = orders_bucket(n)
            if any(row["text"].casefold() == cleaned.casefold() for row in bucket["orders"]):
                return app_api._json(200, orders_payload(n))
            if len(bucket["orders"]) >= order_max_orders:
                raise app_api.Refusal(409, "refused",
                                      f"At most {order_max_orders} standing orders can be in force.")
            oid = f"o{bucket['next_id']}"
            bucket["next_id"] += 1
            bucket["orders"].append({
                "id": oid,
                "text": cleaned,
                "by": "operator",
                "added_at": app_api.stamp(time.time()),
                "refusals": 0,
                "dropped_at": None,
                "dropped_by": None,
                "asked": "",
                "replaced_by": None,
            })
            return app_api._json(200, orders_payload(n))

    def drop_instance_order_route(req, n):
        body = app_api._body(req)
        unknown = set(body) - {"id"}
        if unknown:
            raise app_api.Refusal(400, "bad_request", "Only id may be sent.")
        oid = body.get("id")
        if not isinstance(oid, str) or not order_id_re.match(oid):
            raise app_api.Refusal(400, "bad_request", "Invalid standing order id.")
        with orders_lock:
            bucket = orders_bucket(n)
            for index, row in enumerate(bucket["orders"]):
                if row["id"] == oid:
                    dropped = dict(bucket["orders"].pop(index))
                    dropped["dropped_at"] = app_api.stamp(time.time())
                    dropped["dropped_by"] = "operator"
                    dropped["asked"] = ""
                    dropped["replaced_by"] = None
                    bucket["dropped"].insert(0, dropped)
                    return app_api._json(200, orders_payload(n))
            if any(row["id"] == oid for row in bucket["dropped"]):
                raise app_api.Refusal(409, "refused", f"Standing order {oid} was already dropped.")
            raise app_api.Refusal(404, "not_found", f"No standing order {oid}.")

    urgent_alert_id_re = re.compile(r"^u[1-9][0-9]*$")
    urgent_alerts_lock = threading.Lock()
    urgent_alert_devices = [
        {"device": "fixture-iphone", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"},
    ]
    urgent_alerts_store: dict[str, dict] = {
        "tundra": {
            "alerts": [
                {
                    "id": "u4",
                    "event": "Parcel courier announces delivery window for the studio equipment",
                    "words": ["courier", "delivery window", "tracking #4091"],
                    "asked": "Tell me at once when the courier sends the delivery window for the studio gear.",
                    "created_at": app_api.stamp((started - timedelta(hours=6)).timestamp()),
                    "expires_at": app_api.stamp((started + timedelta(days=2)).timestamp()),
                    "ended_at": None,
                    "ended_by": None,
                    "sent_count": 1,
                    "last_sent_at": app_api.stamp((started - timedelta(hours=2)).timestamp()),
                },
                {
                    "id": "u5",
                    "event": "Greenhouse workshop confirms Saturday booking",
                    "words": ["greenhouse", "saturday booking", "bench slot"],
                    "asked": "Let me know urgently as soon as the greenhouse workshop confirms Saturday.",
                    "created_at": app_api.stamp((started - timedelta(hours=1)).timestamp()),
                    "expires_at": app_api.stamp((started + timedelta(days=3)).timestamp()),
                    "ended_at": None,
                    "ended_by": None,
                    "sent_count": 0,
                    "last_sent_at": None,
                },
            ],
            "ended": [
                {
                    "id": "u3",
                    "event": "Train line disruption between Bologna and Porretta",
                    "words": ["bologna", "porretta", "line disruption"],
                    "asked": "Tell me at once if there is any disruption on the Porretta line today.",
                    "created_at": app_api.stamp((started - timedelta(days=2)).timestamp()),
                    "expires_at": app_api.stamp((started - timedelta(days=1)).timestamp()),
                    "ended_at": app_api.stamp((started - timedelta(days=1)).timestamp()),
                    "ended_by": "expired",
                    "sent_count": 0,
                    "last_sent_at": None,
                },
                {
                    "id": "u2",
                    "event": "Printer technician confirms arrival time",
                    "words": ["technician", "arrival", "service visit"],
                    "asked": "Ping me urgently as soon as the technician confirms when they are coming.",
                    "created_at": app_api.stamp((started - timedelta(days=5)).timestamp()),
                    "expires_at": app_api.stamp((started - timedelta(days=2)).timestamp()),
                    "ended_at": app_api.stamp((started - timedelta(days=4)).timestamp()),
                    "ended_by": "instance",
                    "sent_count": 1,
                    "last_sent_at": app_api.stamp((started - timedelta(days=4)).timestamp()),
                },
                {
                    "id": "u1",
                    "event": "Mountain hut replies about winter room availability",
                    "words": ["mountain hut", "room availability"],
                    "asked": "Alert me immediately if the mountain hut writes back about a room.",
                    "created_at": app_api.stamp((started - timedelta(days=9)).timestamp()),
                    "expires_at": app_api.stamp((started - timedelta(days=6)).timestamp()),
                    "ended_at": app_api.stamp((started - timedelta(days=8)).timestamp()),
                    "ended_by": "operator",
                    "sent_count": 0,
                    "last_sent_at": None,
                },
            ],
        },
    }

    def urgent_alerts_bucket(n: str) -> dict:
        return urgent_alerts_store.setdefault(n, {"alerts": [], "ended": []})

    def urgent_alerts_payload(n: str) -> dict:
        bucket = urgent_alerts_store.get(n)
        active = [dict(row) for row in bucket["alerts"]] if bucket else []
        ended = [dict(row) for row in bucket["ended"][:20]] if bucket else []
        return {
            "alerts": active,
            "ended": ended,
            "devices": [dict(d) for d in urgent_alert_devices],
        }

    def instance_urgent_alerts_route(req, n):
        with urgent_alerts_lock:
            return app_api._json(200, urgent_alerts_payload(n))

    def cancel_instance_urgent_alert_route(req, n):
        body = app_api._body(req)
        unknown = set(body) - {"id"}
        if unknown:
            raise app_api.Refusal(400, "bad_request", "Only id may be sent.")
        uid = body.get("id")
        if not isinstance(uid, str) or not urgent_alert_id_re.match(uid):
            raise app_api.Refusal(400, "bad_request", "Invalid urgent alert id.")
        with urgent_alerts_lock:
            bucket = urgent_alerts_bucket(n)
            for index, row in enumerate(bucket["alerts"]):
                if row["id"] == uid:
                    ended = dict(bucket["alerts"].pop(index))
                    ended["ended_at"] = app_api.stamp(time.time())
                    ended["ended_by"] = "operator"
                    bucket["ended"].insert(0, ended)
                    return app_api._json(200, urgent_alerts_payload(n))
            if any(row["id"] == uid for row in bucket["ended"]):
                raise app_api.Refusal(409, "refused", f"Urgent alert {uid} has already ended.")
            raise app_api.Refusal(404, "not_found", f"No urgent alert {uid}.")

    def chat_model_menu(name):
        own, effort = chatmodel._own(name)
        models = ("codex/gpt-6.2-sol", "claudecode/claude-opus-5-5")
        choices = [{"model": model, "name": chatmodel.display_name(model), "backend": opconfig.backend(model),
                    "efforts": list(opconfig.effort_choices(inst / name, model) or ())} for model in models]
        return {"own": {"model": own, "name": chatmodel.display_name(own), "effort": effort},
                "backends": [{"id": backend, "label": opconfig.backend_label(backend)}
                             for backend in ("codex", "claudecode")], "choices": choices}

    document_picks = {}

    def google_documents(req, alias):
        app_api._local_only(req)
        empty = {"state": "none", "granted": [], "refused": [], "error": None}
        if req.method == "GET":
            return app_api._json(200, document_picks.get(alias, empty))
        data = app_api._body(req)
        if set(data) != {"name"}:
            raise app_api.Refusal(400, "bad_request", "Send the instance name.")
        name = app_api._text(data, "name")
        if name not in names():
            raise app_api.Refusal(404, "not_found", f"No instance named {name!r}.")
        try:
            granted, refused = gdoc_edit.add(name, alias, [GOOGLE_DOC_ID], {})
        except google_mod.AccountError as e:
            raise app_api.Refusal(409, "refused", str(e), **app_api.fix_of(e)) from None
        document_picks[alias] = {**empty, "state": "done", "granted": granted, "refused": refused}
        return app_api._json(200, {"url": "about:blank"})

    fixture_routes = {
        rf"/google/{app_api.ALIAS}/documents": {"GET": google_documents, "POST": google_documents},
        r"/messengers/(?P<app>signal|whatsapp)/chats": {"GET": messenger_chats},
        r"/apple-reminders/allow": {"POST": allow_reminders},
        r"/messengers/signal/allow": {"POST": allow_signal},
        r"/server/restart": {"GET": server_restart, "POST": server_restart},
    }
    key_patterns = {rf"/keys/{app_api.N}", rf"/keys/{app_api.N}/delete", rf"/keys/{app_api.N}/login",
                    rf"/keys/{app_api.N}/code", rf"/keys/{app_api.N}/devices",
                    rf"/keys/{app_api.N}/account", rf"/keys/{app_api.N}/reveal"}
    order_patterns = {rf"/orders/{app_api.N}", rf"/orders/{app_api.N}/drop"}
    urgent_alert_patterns = {rf"/urgent-alerts/{app_api.N}", rf"/urgent-alerts/{app_api.N}/cancel"}
    overridden_patterns = key_patterns | order_patterns | urgent_alert_patterns
    routes = [(pattern, fixture_routes.get(pattern, methods))
              for pattern, methods in app_api.ROUTES
              if pattern != r"/heartbeat" and pattern not in overridden_patterns]
    def mail_preview(req, n):
        body = app_api._body(req)
        if not core.mail_grants(n):                    # `mailpreview-off`, or its access switched off in the app
            return app_api.error(409, "refused", "This account is no longer shared with the instance.")
        status, payload = _mail_preview_fixture(body.get("url"), body.get("brief", False))
        if status != 200:
            return app_api.error(status, payload["code"], payload["message"])
        return app_api._json(status, payload)

    routes = [
        (rf"/chat/{app_api.N}/mail-preview", {"POST": mail_preview}),
        (rf"/calendar/{app_api.N}", {"GET": calendar_listing}),
        (rf"/calendar/{app_api.N}/(?P<action>thread|mute)", {"POST": calendar_action}),
        (rf"/keys/{app_api.N}", {"GET": instance_keys_route, "POST": instance_keys_route}),
        (rf"/keys/{app_api.N}/login", {"POST": fill_instance_login_route}),
        (rf"/keys/{app_api.N}/code", {"POST": instance_login_code_route}),
        (rf"/keys/{app_api.N}/devices", {"POST": instance_devices_route}),
        (rf"/keys/{app_api.N}/account", {"POST": change_instance_account_route}),
        (rf"/keys/{app_api.N}/reveal", {"POST": reveal_instance_account_route}),
        (rf"/keys/{app_api.N}/delete", {"POST": delete_instance_key_route}),
        (rf"/orders/{app_api.N}", {"GET": instance_orders_route, "POST": instance_orders_route}),
        (rf"/orders/{app_api.N}/drop", {"POST": drop_instance_order_route}),
        (rf"/urgent-alerts/{app_api.N}", {"GET": instance_urgent_alerts_route}),
        (rf"/urgent-alerts/{app_api.N}/cancel", {"POST": cancel_instance_urgent_alert_route}),
        (r"/heartbeat", {"GET": heartbeat}),
        *routes,
    ]

    remarkable_installed = base / "remarkable-installed"
    remarkable_paired = base / "remarkable-paired"

    def run_json(args, timeout=60, who="top", input=None):
        # The setup verbs (docs/app-api.md §18), faked over this folder: never the real subprocess runner, which would
        # run them against this checkout's own .env and instances. An unknown verb raises.
        if not args:
            raise ValueError("fixture command needs a verb")
        state = _read_json(setup_state)
        if args[0] == "new" and len(args) >= 2:
            name = args[1]
            then = args[args.index("--paused-until-first-reply") + 1] if "--paused-until-first-reply" in args else None
            if not core.NAME_RE.match(name) or name == "operator":
                return 2, [{"ok": False, "error": "instance names: lowercase letters, digits and '-', starting with a "
                                                  "letter (not 'operator')"}]
            if (inst / name).exists():
                return 2, [{"ok": False, "error": f"instance {name!r} already exists"}]
            if then:                                   # as `shaft new`: paused before its folders exist
                core.set_paused(name, True, reason="waiting for the operator's first reply", note=False)
                core.write_first_reply(name, then)
            root = make_instance(name)
            (root / "drive.md").write_text((template / "drive.md").read_text())
            state["created"] = sorted({*state.get("created", []), name})      # `new` finished: its mind store's commit
            _write_json(setup_state, state)
            return 0, [{"ok": True, "name": name, "branch": f"instance/{name}", "worktree": str(root),
                        "paused": bool(then)}]
        if args[0] == "first-reply" and len(args) >= 3:
            out: list[str] = []
            with mock.patch.object(shaft_cli, "print", create=True,
                                   side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                code = shaft_cli.cmd_first_reply(args[1], args[2], True)
            return code, [json.loads(line) for line in out]
        if args[:2] == ["secrets", "set"] and len(args) >= 3:
            if not (input or "").strip():
                return 1, [{"ok": False, "error": f"no value for {args[2]} on stdin"}]
            state["secrets"] = sorted({*state.get("secrets", []), args[2]})
            _write_json(setup_state, state)
            return 0, [{"ok": True, "name": args[2]}]
        if args == ["secrets", "list", "--json"]:
            return 0, [{"ok": True, "names": state.get("secrets", [])}]
        if args == ["remarkable", "pair", "--json"]:
            if (input or "").strip() != "abcdefgh":
                return 1, [{"ok": False, "error": "the reMarkable cloud did not accept the code"}]
            remarkable_installed.touch()
            remarkable_paired.touch()
            return 0, [{"ok": True, **remarkable_mod.status(), "said": "paired with the reMarkable cloud"}]
        if args == ["remarkable", "unpair", "--json"]:
            remarkable_paired.unlink(missing_ok=True)
            return 0, [{"ok": True, **remarkable_mod.status(), "said": "pairing forgotten"}]
        if args == ["remarkable", "--json"]:
            return 0, [{"ok": True, **remarkable_mod.status(), "said": "status",
                        "instances": {name: core.remarkable_enabled(name) for name in names()}}]
        if args == ["telegram", "pair", "--json"]:          # the real code on this folder; "sent" PAIR_AFTER_S later
            try:
                code = telegram_mod.new_pairing_code()
            except telegram_mod.TelegramError as e:
                return 1, [{"ok": False, "error": str(e)}]
            timer = threading.Timer(PAIR_AFTER_S, telegram_mod.try_pair, ({"id": 1, "username": "fixture_operator"}, code))
            timer.daemon = True
            timer.start()
            return 0, [{"ok": True, "code": code, "minutes": telegram_mod.PAIR_MINUTES}]
        if args[:2] == ["provider", "use"] and len(args) >= 3:
            return provider_use(args[2], _flags(args[3:]), state)
        if args[:2] == ["provider", "check"] and len(args) >= 3:
            return provider_check(args[2], state)
        raise ValueError(f"the fixture server has no fake for {' '.join(args[:2])}")

    def provider_use(provider: str, flags: dict, state: dict):
        if provider == "custom":
            for need, why in (("model", "custom needs --model (the model name on the endpoint)"),
                              ("price_in", "custom needs --price-in and --price-out (dollars per million tokens): an "
                                           "unpriced model would spend money the daily cap cannot count"),
                              ("price_out", "custom needs --price-in and --price-out (dollars per million tokens): an "
                                            "unpriced model would spend money the daily cap cannot count"),
                              ("base_url", "custom needs --base-url (the OpenAI-compatible endpoint, e.g. https://host/v1)")):
                if need not in flags:
                    return 2, [{"ok": False, "error": why}]
            model = "custom/" + flags["model"].removeprefix("custom/")
        elif "model" in flags and provider == "openrouter" and not flags["model"].startswith("openrouter/"):
            return 2, [{"ok": False, "error": f"--model for openrouter is an openrouter/… model, not {flags['model']!r}"}]
        else:
            model = flags.get("model") or {"openrouter": "openrouter/xiaomi/mimo-v2.6-pro",
                                           "codex": "codex/gpt-6-astra"}[provider]
        functions = ["instances", "judge", "judge2", "coder", "consult", "describe", "recap", "trial"]
        off: dict[str, str] = {}
        if provider == "openrouter" and "OPENROUTER_API_KEY" not in state.get("secrets", []):
            off = {fn: "OPENROUTER_API_KEY is not set (shaft secrets set OPENROUTER_API_KEY)" for fn in functions}
        if provider == "codex":
            functions.remove("instances")          # an instance's own model is chosen per instance
        if provider == "custom":
            functions.remove("trial")              # `none`: a choice, not a gap
            if not flags.get("vision"):
                off["describe"] = f"{model} does not read images: mark it with SHAFT_CUSTOM_VISION"
        judge = "custom/" + flags["judge_model"].removeprefix("custom/") if flags.get("judge_model") else None
        state["provider"] = {"name": provider, "models": [m for m in (model, judge) if m]}
        _write_json(setup_state, state)
        return 0, [{"ok": True, "provider": provider, "model": model, "changed": ["SHAFT_JUDGE_MODELS"], "written": {},
                    "covers": [fn for fn in functions if fn not in off], "off": off, "not_live": {}}]

    def provider_check(provider: str, state: dict):
        used = state.get("provider") or {}
        if used.get("name") != provider:
            return 1, [{"ok": False, "model": None,
                        "error": f"no {provider}/ model is configured: run shaft provider use {provider}"}]
        rows = []
        for model in used["models"]:
            error = None
            if provider == "openrouter" and "OPENROUTER_API_KEY" not in state.get("secrets", []):
                error = "OpenRouter HTTP 401: No auth credentials found"
            elif "fail" in model:
                error = f"{model}: HTTP 404: the fixture's endpoint has no such model"
            rows.append({"ok": error is None, "model": model, "error": error})
        return (0 if all(r["ok"] for r in rows) else 1), rows

    def run_now(args, timeout=60, who="top", input=None):
        # Never fall through to actions' real subprocess runner, including for an unknown verb.
        if not args:
            raise ValueError("fixture command needs a verb")
        verb = args[0]
        if verb == "archive" and len(args) == 5 and args[1] == "access":
            from supervisor import archive, archive_access
            _, _, name, section, level = args
            if name not in names():
                return False, f"no instance named {name!r}"
            try:
                archive_access.change_access(name, archive_access.ALL if section == "all" else section,
                                             None if level == "off" else level)
            except (archive.Refused, OSError) as exc:
                return False, f"refused: {exc}"
            return True, "Archive access saved."
        if verb == "docs":
            out = []
            name, action, path = args[1:4]
            with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                code = docs.command(name, action, path, args[5] if action == "set" else None, args[-1])
            return code == 0, out[-1] if out else ""
        if verb == "config" and len(args) >= 4 and args[2] == "set":
            name = args[1]
            if name not in names():
                return False, f"no instance named {name!r}"
            config = inst / name / "config.env"
            lines = config.read_text().splitlines()
            for pair in args[3:]:
                key, _, value = pair.partition("=")
                lines = [l for l in lines if not l.startswith(f"{key}=")] + [f'{key}="{value}"']
            config.write_text("\n".join(lines) + "\n")
            return True, f"{name}: saved {', '.join(p.partition('=')[0] for p in args[3:])}"
        if verb == "drive" and len(args) >= 7 and args[2] == "set":          # the real verb, on this folder
            out = []
            with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                code = opconfig.drive_command(args[1], "set", args[args.index("--file") + 1],
                                              args[args.index("--expect-sha") + 1])
            return code == 0, out[-1] if out else ""
        if verb in ("tailnet", "settings"):              # the real verbs, on this folder's settings file
            from supervisor import settings as settings_mod, tailnet as tailnet_mod
            out = []
            with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                if verb == "tailnet":
                    code = tailnet_mod.command(*(args[1:4] + [None] * (4 - len(args))))
                else:
                    items, expect, unset, rest = [], [], [], list(args[2:])
                    from_web = "--from-web" in rest
                    rest = [a for a in rest if a != "--from-web"]
                    while rest:
                        a = rest.pop(0)
                        if a == "--expect":
                            expect.append(rest.pop(0))
                        elif a == "--expect-unset":
                            unset.append(rest.pop(0))
                        else:
                            items.append(a)
                    code = settings_mod.command(args[1], items, expect, unset, from_web=from_web)
            return code == 0 and not (out and out[-1].startswith("refused")), out[-1] if out else ""
        if verb == "share" and len(args) in (3, 4):        # the real check and setting, on this folder
            write = {"--write": True, "--read-only": False}.get(args[2])
            args = [a for a in args if a not in ("--write", "--read-only")]
            name = args[1]
            if name not in names():
                return False, f"no instance named {name!r}"
            try:
                if args[2] == "off":
                    core.remove_shared_folder(name, args[3] if len(args) == 4 else None)
                else:
                    core.add_shared_folder(name, args[2], write)
            except ValueError as e:
                return False, str(e)
            held = core.shared_folders(name)
            return True, "; ".join(f"{name} may read {p} as shared/{label}/" for label, p in held.items()) \
                or f"{name} has no shared folder"
        if verb == "kill" and len(args) >= 2:              # nothing runs in a fixture: pause, as `shaft kill` does
            if args[1] not in names():
                return False, f"no instance named {args[1]!r}"
            core.set_paused(args[1], True, reason="a kill", note=False)
            return True, f"killed {args[1]}: nothing was running"
        if verb == "delete" and args[2:3] == ["--yes"]:    # the folder goes; the archive line as delete.delete says it
            from supervisor import archive
            name = args[1]
            if name not in names():
                return False, f"not deleted: no instance named {name!r}, and nothing of one left"
            try:
                archive.retire(name, args[4] if args[3:4] == ["--unsaved"] else "")
            except archive.Refused as e:
                return False, f"not deleted: {e}"
            shutil.rmtree(inst / name)
            archive.forget_generation(name)
            for flag in (core.SUP_DIR / f"paused-{name}", core.SUP_DIR / f"first-reply-{name}"):
                flag.unlink(missing_ok=True)
            return True, f"archive: .supervisor/deleted/{name}-fixture.tar.gz (RESTORE.md inside)"
        if args == ["browser", "install"]:                # never Playwright: a version recorded here
            state = _read_json(setup_state)
            state["browser"] = "1.58.0-fixture"
            _write_json(setup_state, state)
            return True, "Chromium 1.58.0-fixture installed"
        if verb == "tabs" and len(args) in (3, 4):
            name, action = args[1:3]
            if name not in names():
                return False, f"no instance named {name!r}"
            try:
                core.set_browser_tabs(name, action, args[3] if len(args) == 4 else "")
            except ValueError as error:
                return False, str(error)
            return True, f"{name}: browser tabs setting saved"
        if verb in ("reminders", "event-threads") and len(args) == 3 and args[2] in ("on", "off"):
            if args[1] not in names():
                return False, f"no instance named {args[1]!r}"
            set_enabled = core.set_reminders_enabled if verb == "reminders" else core.set_event_threads_enabled
            set_enabled(args[1], args[2] == "on")
            return True, f"{args[1]}: {verb} {args[2]}"
        if verb == "event-threads" and len(args) == 4 and args[2] == "quiet" and args[3] in ("on", "off"):
            from supervisor import event_threads
            if args[1] not in names():
                return False, f"no instance named {args[1]!r}"
            event_threads.set_quiet(args[1], args[3] == "on")
            return True, f"{args[1]}: event threads quiet {args[3]}"
        if verb == "location" and len(args) == 3 and args[2] in ("on", "off"):   # the real switch, on this folder
            if args[1] not in names():
                return False, f"no instance named {args[1]!r}"
            core.set_location_enabled(args[1], args[2] == "on")
            return True, f"{args[1]}: location {args[2]}"
        if verb == "ask-first" and len(args) == 3 and args[2] in ("on", "off"):
            if args[1] not in names():
                return False, f"no instance named {args[1]!r}"
            actions.set_asks_first(args[1], args[2] == "on")
            return True, f"{args[1]}: ask-first {args[2]}"
        if verb == "allowances" and len(args) == 4 and args[2] == "stop":
            name, ident = args[1], args[3]
            if name not in names():
                return False, f"no instance named {name!r}"
            row = allowances.stop(name, ident)
            return (True, f"{name}: stopped {row['label']}") if row else (False, f"{name}: {ident} is not in force")
        if verb == "remarkable" and len(args) == 3 and args[2] in ("on", "off"):
            name, op = args[1], args[2]
            if name not in names():
                return False, f"no instance named {name!r}"
            core.set_remarkable_enabled(name, op == "on")
            return True, f"{name}: remarkable {op}"
        if verb == "apple-reminders" and len(args) in (3, 6):
            name, op = args[1:3]
            if name not in names():
                return False, f"no instance named {name!r}"
            try:
                return True, apple_reminders_mod.change_grant(name, op, args[-1] if len(args) == 6 else "",
                                                              ids_only=True)
            except (ValueError, apple_reminders_mod.ReaderError) as e:
                return False, str(e)
        if verb == "printing" and len(args) in (3, 4):   # per-printer allow-list on this folder, never lpstat
            name, op = args[1], args[2]
            if name not in names():
                return False, f"no instance named {name!r}"
            grants = core.printer_grants(name)
            if op == "off" and len(args) == 3:
                core.set_printer_grants(name, [])
                return True, f"{name}: no printers"
            if op == "on" and len(args) == 3:
                default = next((p["name"] for p in FIXTURE_PRINTERS if p.get("default")), None)
                if default is None:
                    return False, "no default printer is set on this Mac"
                updated = core.set_printer_grants(name, [*grants, default])
                return True, f"{name}: printers {', '.join(updated)}"
            if op == "allow" and len(args) == 4:
                what = args[3].strip()
                valid = [p["name"] for p in FIXTURE_PRINTERS]
                if what not in valid:
                    return False, f"printer {what!r} is not on this Mac; printers: {', '.join(valid)}"
                updated = core.set_printer_grants(name, [*grants, what])
                return True, f"{name}: printers {', '.join(updated)}"
            if op == "deny" and len(args) == 4:
                what = args[3].strip()
                updated = core.set_printer_grants(name, [g for g in grants if g != what])
                return True, f"{name}: " + (f"printers {', '.join(updated)}" if updated else "no printers")
        if verb == "tools" and len(args) == 4 and args[2] in ("on", "off"):
            name, tool = args[1], args[3]
            if name not in names():
                return False, f"no instance named {name!r}"
            off = core.disabled_tools(name)
            core._update_tool_settings(name, off=sorted(off - {tool} if args[2] == "on" else off | {tool}))
            return True, f"{name}: {tool} {args[2]}"
        if verb == "messenger" and len(args) == 5:
            return messenger_grant(*args[1:])
        if verb == "mail" and args[2:] == ["off"] and args[1] in names():   # every grant and the watch's choice
            core.set_mail_grants(args[1], [])
            core.set_mail_watch(args[1], [])
            return True, f"{args[1]} may read: no mail"
        if verb == "mail" and len(args) >= 4 and args[2] in ("watch", "unwatch"):
            return mail_watch_choice(args)
        if verb == "gchat" and len(args) == 4 and args[2] in ("sign", "unsign"):
            return google_grant(args)
        if verb == "gdocs" and len(args) == 5:
            _, name, op, alias, what = args
            if name not in names():
                return False, f"no instance named {name!r}"
            try:
                file = gdoc_edit.parse_id(what)
                if op == "grant":
                    granted, refused = gdoc_edit.add(name, alias, [file], {})
                    if not granted:
                        return False, " ".join(refused)
                elif op == "revoke":
                    core.change_gdocs_grants(name, lambda rows: [
                        g for g in rows if (g["account"], g["file"]) != (alias, file)])
                else:
                    return False, "Choose grant or revoke"
            except (gdoc_edit.Refused, google_mod.AccountError) as e:
                return False, str(e)
            return True, f"{name}: Google Docs {op} {alias}/{file}"
        if verb in ("mail", "calendar", "gdrive", "gchat") and len(args) >= 4 and args[2].startswith(("grant", "revoke")):
            return google_grant(args)
        if args[:2] == ["telegram", "token"] and len(args) == 3:
            name, token = args[2], (input or "").strip()
            if ":" not in token or "bad" in token:
                return False, "not saved: Telegram refused the token (Unauthorized)"
            state = _read_json(setup_state)
            state["telegram"] = sorted({*state.get("telegram", []), name})
            _write_json(setup_state, state)
            telegram_mod.remember_bot(name, f"{name}_fixture_bot")
            return True, f"saved: {name} answers on Telegram as @{name}_fixture_bot"
        if args == ["telegram", "on"]:                    # never launchd: a live record of this process
            if not _read_json(setup_state).get("telegram"):
                return False, "no bot tokens yet: shaft telegram token <instance>"
            _service_record(base, "telegram", os.getpid())
            return True, "telegram installed (fixture): starts at login, restarted if it stops"
        if verb in ("limits", "channel", "pause", "resume"):
            name = args[1]
            if name not in names():
                raise ValueError(f"unknown fixture instance: {name}")
            # HTML web_config actions still use these commands; app settings write in process.
            if verb == "limits":
                if len(args) != 4 or args[2] != "cloud-cap":
                    raise ValueError(f"unsupported fixture limits: {args}")
                try:
                    amount = core.limit_value("cloud-cap", args[3])
                except ValueError as e:
                    return False, str(e)
                core._update_tool_settings(name, cloud_daily_usd=amount)
            elif verb == "channel":
                try:
                    channel.set_preference(name, args[2])
                except ValueError as e:
                    return False, str(e)
            else:
                core.set_paused(name, verb == "pause", reason=who)
            return True, "saved in fixture"
        if args in (["api", "on"], ["api", "restart"]):
            time.sleep(0.2)
            _restart_service(base, "api")
            return True, "fixture API restarted"
        if args == ["web", "restart"]:
            _restart_service(base, "web")
            return True, "fixture web service restarted"
        if args in (["autonomy", "restart"], ["autonomy", "restart", "--cancel"]):
            request = base / "sup" / "scheduler-restart.json"
            drain = base / "sup" / "scheduler-drain.json"
            if "--cancel" in args:
                previous = autonomy.restart_request() or autonomy.drain_status() or {}
                request.unlink(missing_ok=True)
                _write_json(drain, {**previous, "state": "cancelled", "waiting": []})
            else:
                rec = _read_json(base / "sup" / "services" / "scheduler.json")
                now = time.time()
                pending = {"pid": rec["pid"], "at": now, "deadline": now + 3600,
                           "requested": datetime.now().isoformat(), "by": who}
                _write_json(request, pending)
                busy = _read_json(base / "services.json").get("busy", "")
                _write_json(drain, {**pending, "state": "draining", "waiting": [busy] if busy else []})
            return True, "fixture scheduler drain updated"
        raise ValueError(f"unsupported fixture command: {args}")

    def google_grant(args):
        # The grant verbs over this folder's account and lists: the real setters, never Google.
        verb, name, op, alias = args[:4]
        what = args[4] if len(args) > 4 else ""
        if name not in names():
            return False, f"no instance named {name!r}"
        if verb == "gchat" and op in ("sign", "unsign"):
            grants = core.gchat_grants(name)
            prior = next((g for g in grants if g["account"] == alias), {})
            if not prior.get("send" if op == "sign" else "signed"):
                return False, f"{name} cannot {op} Chat messages on {alias}"
            core.set_gchat_grants(name, [g for g in grants if g["account"] != alias]
                                  + [{**prior, "signed": op == "sign"}])
            return True, f"{name}: Chat {op} {alias}"
        if not google_mod.account(alias):
            return False, f"no Google account {alias!r} (logged in: {', '.join(google_mod.accounts()) or 'none'})"
        if op.startswith("revoke"):                     # never contacts Google: the stored grant only
            return google_revoke(verb, name, op, alias, what)
        if verb == "mail":
            if (what not in GOOGLE_LABELS and what != "*") or "Refused" in what:   # "*": the whole mailbox
                return False, f"not granted: Gmail has no label {what!r} for {alias} (fixture)"
            prior = next((g for g in core.mail_grants(name) if (g["account"], g["label"]) == (alias, what)), {})
            core.set_mail_grants(name, core.mail_grants(name) + [{"account": alias, "label": what,
                                                                  **({"draft": True} if op == "grant-draft"
                                                                     or prior.get("draft") else {})}])
            return True, f"{name}: mail {op} {alias}/{what}"
        if verb == "calendar":
            cal = next((c for c in GOOGLE_CALENDARS if what in (c["id"], c["title"]) or (what == "primary" and c["primary"])),
                       None)
            if not cal:
                return False, f"not granted: {alias} has no calendar {what!r} (fixture)"
            grants = [g for g in core.calendar_grants(name) if (g["account"], g["calendar"]) != (alias, cal["id"])]
            prior = next((g for g in core.calendar_grants(name) if (g["account"], g["calendar"]) == (alias, cal["id"])), {})
            write = op == "grant-write" or prior.get("write") is True
            if op == "grant-write" and cal["access"] not in ("owner", "writer"):
                return False, f"not granted: {alias} may only read {cal['title']} (fixture)"
            core.set_calendar_grants(name, grants + [{"account": alias, "calendar": cal["id"], "name": cal["title"],
                                                      **({"write": True} if write else {})}])
            return True, f"{name}: calendar {op} {alias}/{cal['id']}"
        if verb == "gdrive":
            core.set_gdrive_grants(name, [g for g in core.gdrive_grants(name) if g["account"] != alias]
                                   + [{"account": alias, "reach": "all" if "--all" in args else "own"}])
            return True, f"{name}: Drive {alias}"
        prior = next((g for g in core.gchat_grants(name) if g["account"] == alias), {})
        core.set_gchat_grants(name, [g for g in core.gchat_grants(name) if g["account"] != alias]
                              + [{**prior, "account": alias, "send": op == "grant-send" or bool(prior.get("send"))}])
        return True, f"{name}: Chat {op} {alias}"

    def mail_watch_choice(args):
        # `mail <n> watch|unwatch <alias> [<label>]` as the CLI decides it: a label it reads, on the real setter
        name, op, alias = args[1:4]
        what = args[4] if len(args) > 4 else ""
        if name not in names():
            return False, f"no instance named {name!r}"
        watched = core.mail_watch(name)
        if op == "unwatch":
            if what and {"account": alias, "label": what} not in watched:
                return False, f"{name} does not watch {alias}/{what} by choice"
            core.set_mail_watch(name, [w for w in watched if w["account"] != alias
                                       or (what and w["label"] != what)])
            return True, f"{name}: mail unwatch {alias}/{what or '(every label)'}"
        held = {g["label"] for g in core.mail_grants(name) if g["account"] == alias}
        if what == "*" or (what not in held and "*" not in held) or what not in GOOGLE_LABELS:
            return False, f"{name} cannot read {alias}/{what}: grant it (or the whole mailbox) first"
        core.set_mail_watch(name, watched + [{"account": alias, "label": what}])
        return True, f"{name}: mail watch {alias}/{what}"

    def google_revoke(verb, name, op, alias, what):
        if verb == "mail":
            grants = core.mail_grants(name)
            hits = [g for g in grants if (g["account"], g["label"]) == (alias, what)]
            if not hits:
                return False, f"{name} has no grant {alias}/{what}"
            rest = [g for g in grants if g not in hits]
            if op == "revoke-draft":
                rest += [{k: v for k, v in g.items() if k != "draft"} for g in hits]
            core.set_mail_grants(name, rest)
        elif verb == "calendar":
            grants = core.calendar_grants(name)
            hits = [g for g in grants if g["account"] == alias and what in (g["calendar"], g["name"])]
            if not hits or (op == "revoke-write" and not any(g.get("write") for g in hits)):
                return False, f"{name} has no calendar {op} grant {alias}/{what}"
            rest = [g for g in grants if g not in hits]
            if op == "revoke-write":
                rest += [{k: v for k, v in g.items() if k != "write"} for g in hits]
            core.set_calendar_grants(name, rest)
        elif verb == "gdrive":
            core.set_gdrive_grants(name, [g for g in core.gdrive_grants(name) if g["account"] != alias])
        elif op == "revoke-send":                       # back to reading only
            grants = core.gchat_grants(name)
            prior = next((g for g in grants if g["account"] == alias), {})
            if not prior.get("send"):
                return False, f"{name} has no Chat send grant {alias}"
            core.set_gchat_grants(name, [g for g in grants if g["account"] != alias]
                                  + [{**prior, "send": False}])
        else:
            core.set_gchat_grants(name, [g for g in core.gchat_grants(name) if g["account"] != alias])
        return True, f"{name}: {verb} {op} {alias} {what}".strip()

    def forbidden_launchctl(*args):
        raise AssertionError(f"fixture must not query launchd: {args}")

    real_alive = version._alive

    def alive(pid):
        # The initial pid really lives. Later fake pids model a replacement without spawning any process.
        return real_alive(pid) or any(
            (rec := _read_json(base / "sup" / "services" / f"{name}.json")).get("fixture")
            and rec.get("pid") == pid for name in ("api", "scheduler"))

    real_access = setup_access.access

    def access(name):
        # The key and the bot this fixture recorded (by name only) say what is set
        state = _read_json(setup_state)
        return {**real_access(name), "web_search": "SCRAPEBADGER_API_KEY" in state.get("secrets", []),
                "telegram": name in state.get("telegram", [])}

    def save_google_keys(values):
        state = _read_json(setup_state)
        state["google_keys"] = sorted({*state.get("google_keys", []), *values})
        _write_json(setup_state, state)

    def google_consent(address, client, wanted, secrets_env, open_url=None, stop=None, **kw):
        # Use the supervisor's login routes, including DELETE, with a simulated browser answer.
        open_url("https://accounts.google.com/")
        if stop is not None and stop.is_set():
            raise google_mod.AccountError("Google sign-in was cancelled.")
        return {"address": address, "client": client, "refresh_token": "fixture", "scope": " ".join(wanted)}

    def supervisor_settings():
        # `shaft settings --json` in this process, on this folder's settings file: never a subprocess, never the
        # model CLIs' own listings (their menus come from no provider here)
        from supervisor import agycli, codexcli, grokcli, settings as settings_mod
        with mock.patch.object(codexcli, "_effort_listing", return_value={}), \
                mock.patch.object(grokcli, "_model_listing", return_value={}), \
                mock.patch.object(agycli, "_model_listing", return_value={}), \
                mock.patch.object(cloudllm, "_effort_listing", return_value={}):
            return {"settings": settings_mod.listing(), "file": str(core.SETTINGS_FILE)}

    for fake in (run_now, run_json):
        try:
            fake(["unknown-fixture-verb"])
        except ValueError:
            pass
        else:
            raise AssertionError("unknown fixture commands must raise")

    for p in (mock.patch.object(dashboard, "_scheduler_running", return_value=True),
              mock.patch.object(contacts, "ready", return_value=True),
              mock.patch.object(redact, "instance_values", return_value={}),
              mock.patch.object(core, "secrets_env",
                                side_effect=lambda: dict.fromkeys(_read_json(setup_state).get("google_keys", []), "fixture")),
              mock.patch.object(core, "set_secret_env_many", side_effect=save_google_keys),
              mock.patch.object(google_mod, "consent", side_effect=google_consent),
              mock.patch.object(app_api, "_logins", {}),
              mock.patch.object(web_settings, "secrets_env", return_value={}),
              mock.patch.object(web, "respond", respond),
              mock.patch.object(web, "allowed_logins", return_value={ME}),
              mock.patch.object(web, "allowed_hosts", return_value=hosts),
              mock.patch.object(web, "url", return_value=f"http://127.0.0.1:{port}"),
              mock.patch.object(web, "_names", side_effect=names),
              mock.patch.object(core, "TEMPLATE", template),
              # never the Mac's own Playwright cache: the version `browser install` recorded here
              mock.patch("supervisor.browser.version", side_effect=lambda: _read_json(setup_state).get("browser")),
              mock.patch.object(setup_access, "access", side_effect=access),
              mock.patch.object(apple_reminders_mod, "state", side_effect=reminders_state),
              mock.patch.object(apple_reminders_mod, "lists", side_effect=reminders_lists),
              mock.patch.object(web_config, "_messengers", side_effect=messenger_access),
              mock.patch.object(app_api, "ROUTES", routes),
              mock.patch.object(app_api, "_settings_listing", side_effect=supervisor_settings),
              mock.patch.object(shortcuts_mod, "available", return_value=[]),
              mock.patch.object(remarkable_mod, "installed", side_effect=remarkable_installed.exists),
              mock.patch.object(remarkable_mod, "paired", side_effect=remarkable_paired.exists),
              mock.patch.object(printing_mod, "printers", side_effect=lambda: [dict(p) for p in FIXTURE_PRINTERS]),
              # the pickers' lists (§18.7) and a writable calendar's id: this fixture's, never Google's
              mock.patch.object(mail_mod, "labels",
                                side_effect=lambda acct: {n: f"Label_{i}" for i, n in enumerate(GOOGLE_LABELS)}),
              mock.patch.object(calendar_mod, "calendars", side_effect=lambda acct: [dict(c) for c in GOOGLE_CALENDARS]),
              mock.patch.object(gdoc_edit, "check_file", return_value=GOOGLE_DOC_TITLE),
              # The real answer flow settles the card, with a simulated Google write.
              mock.patch.object(gdoc_edit, "apply", return_value=None),
              mock.patch.object(google_mod, "urlopen", pretend_gmail(base)),
              mock.patch.object(google_mod.Account, "token", return_value="fixture"),
              mock.patch.object(calendar_proposals, "_submit", side_effect=lambda row, secrets:
                                {**row["before"], **row["request"]["body"]}),
              # The bots are those `telegram token` recorded (never the real .env)
              mock.patch.object(telegram_mod, "tokens",
                                side_effect=lambda: {n: "fixture" for n in _read_json(setup_state).get("telegram", [])}),
              mock.patch.object(web, "_live", side_effect=lambda n: _state(base).get(n, {})),
              # /app/v1/instances reads it here (state, busy note, model, spend): the same state.json
              mock.patch.object(dashboard, "live_state", side_effect=lambda n, now=None: {"name": n, **_state(base).get(n, {})}),
              mock.patch.object(web, "_next_cycle", side_effect=lambda n: _next(base, n)),
              mock.patch.object(autonomy, "next_cycle", side_effect=lambda n: _next(base, n)),
              mock.patch.object(autonomy, "next_wake",
                                side_effect=lambda n, now=None, interval=None: _state(base).get(n, {}).get("next_check", "never")),
              mock.patch.object(autonomy, "event_wake", lambda *a, **k: None),
              mock.patch.object(core, "INSTANCES", inst), mock.patch.object(messages, "INSTANCES", inst),
              mock.patch.object(commitments, "INSTANCES", inst), mock.patch.object(metrics, "INSTANCES", inst),
              mock.patch.object(jobs, "INSTANCES", inst),
              mock.patch.object(jobs, "uncommitted", return_value=set()),  # fixture plugins have no real git worktree
              mock.patch.object(docs, "instance_root", lambda n: inst / n),
              mock.patch.object(actions, "run_now", side_effect=run_now),
              mock.patch.object(actions, "run_json", side_effect=run_json),
              mock.patch.object(actions, "service_guard", side_effect=lambda name, action:
                                _read_json(base / "services.json").get("busy", "") if name == "api" else ""),
              mock.patch.object(autonomy, "_launchctl", side_effect=forbidden_launchctl),
              mock.patch.object(autonomy, "service_problem",
                                side_effect=lambda name: f"the {name} service is not running in this fixture"),
              mock.patch.object(autonomy, "launchd_pid", side_effect=lambda name:
                                _read_json(base / "sup" / "services" / f"{name}.json").get("pid")),
              mock.patch.object(autonomy, "running", side_effect=lambda name:
                                bool(version.service(name, stale=False))),
              mock.patch.object(version, "_alive", side_effect=alive),
              mock.patch.object(opconfig, "_commit", return_value=False),
              mock.patch.object(chatmodel, "menu", side_effect=chat_model_menu),
              # Settings and Usage derive their responses from the same offered plans and seeded rate report.
              mock.patch.object(planchannel, "models", return_value=["codex/gpt-6.2-sol", "claudecode/claude-opus-5-5"]),
              mock.patch.object(planchannel, "efforts", return_value=(("low", "medium", "high"), "medium")),
              mock.patch.object(planchannel, "rate_limit", return_value=None),
              mock.patch.object(web_chat, "_api_conn", side_effect=lambda timeout: _VoiceAPI(web_chat)),
              mock.patch.object(web_chat, "_headers", side_effect=lambda chat: {"X-Shaft-Conversation": chat["id"]}),
              mock.patch.object(web_chat, "_start", side_effect=lambda cid: _start(web_chat, cid)),
              mock.patch.object(web_chat, "_post", side_effect=lambda chat, route, body, timeout=15:
                                (200, {"warming": True}) if route == "warm" else (202, {})),
              mock.patch.object(web_chat, "_sync_copies", lambda *a, **k: None),
              mock.patch.dict(sys.modules, {"supervisor.apns": apns}),
              mock.patch.object(supervisor, "apns", apns, create=True),
              mock.patch.object(app_api, "apns", apns)):          # it holds the real one when imported before this
        p.start()
    _setup_contacts_mailbox()
    from supervisor import voices
    if "macos" not in voices.available():
        voices.report("macos", [
            {"identifier": "fixture.voice.en", "name": "Example English", "language": "en-US", "quality": "default"},
            {"identifier": "fixture.voice.it", "name": "Example Italian", "language": "it-IT", "quality": "default"},
        ])
    return web, web_chat, messages, webpush


TEMPLATE_DRIVE = "You were created with one innate drive: to improve yourself.\n"   # the fixture template's drive.md


def _flags(args: list[str]) -> dict:
    """`provider use`'s flags as the route passes them (--json dropped): {"model": …, "price_in": …, "vision": True}."""
    out: dict = {}
    rest = [a for a in args if a != "--json"]
    while rest:
        flag = rest.pop(0).removeprefix("--").replace("-", "_")
        if flag == "vision":
            out["vision"] = True
        elif rest:
            value = rest.pop(0)
            out[flag] = float(value) if flag.startswith(("price", "judge_price")) else value
    return out


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(value, indent=1))
    os.replace(temporary, path)


def _service_record(base: Path, name: str, pid: int) -> None:
    _write_json(base / "sup" / "services" / f"{name}.json",
                {"pid": pid, "started": datetime.now().isoformat(), "commit": "fixture", "describe": "fixture", "fixture": True,
                 "settings": {"drain": True} if name == "scheduler" else {}})


def _restart_service(base: Path, name: str) -> None:
    previous = _read_json(base / "sup" / "services" / f"{name}.json")
    _service_record(base, name, max(previous.get("pid", os.getpid()), os.getpid()) + 1)


# -- the instances' state, Next cycle's hint ---------------------------------------------------------------------------
def _state(base: Path) -> dict:
    try:
        return json.loads((base / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def _next(base: Path, name: str) -> str:
    return _state(base).get(name, {}).get("next_cycle") or f"for {name}'s next cycle, which starts at 18:30"


# -- APNs, written down (and with --simctl handed to the simulator) ----------------------------------------------------
def _stub_apns(base: Path) -> ModuleType:
    apns = ModuleType("supervisor.apns")
    path = base / "sup" / "web" / "apns.json"
    pushes = base / "pushes"

    widget_path = path.with_name("apns-widgets.json")

    def devices(store=path):
        try:
            return json.loads(store.read_text())
        except (OSError, ValueError):
            return {}

    def register(device, token, env, topic, platform, store=path, time_sensitive="unknown"):
        if not token or any(c not in "0123456789abcdefABCDEF" for c in token) or len(token) % 2:
            raise ValueError("APNs token must be nonempty hex bytes")
        if env not in ("sandbox", "production") or platform not in ("ios", "macos"):
            raise ValueError("APNs env must be sandbox or production, platform ios or macos")
        if TOPIC and topic != TOPIC:
            raise ValueError(f"APNs topic must equal SHAFT_APNS_TOPIC={TOPIC!r}")
        data = devices(store)
        data[device] = {"token": token.lower(), "env": env, "topic": topic}
        if store == path:
            data[device].update(platform=platform, time_sensitive=time_sensitive)
        else:
            data[device]["registered"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps(data, indent=1))

    def unregister(device, store=path):
        data = devices(store)
        gone = data.pop(device, None) is not None
        if gone:
            store.write_text(json.dumps(data, indent=1))
        return gone

    def refresh_widgets():
        for device in devices(widget_path):
            pushes.mkdir(parents=True, exist_ok=True)
            out = pushes / f"{time.time():.3f}-{device}-widgets.json"
            out.write_text(json.dumps({"aps": {"content-changed": True}}))

    def status(device):
        sub = devices().get(device)
        return {"on": bool(sub), "env": sub and sub["env"], "reason": "" if sub else "device has no APNs token",
                "time_sensitive": (sub or {}).get("time_sensitive", "unknown")}

    def wake(native: dict, event: dict):
        from supervisor import webpush
        from supervisor.web_seen import badge
        for device in native:
            payload = webpush.apns_payload(event, badge(device))   # the real payload: instance and thread
            pushes.mkdir(parents=True, exist_ok=True)
            out = pushes / f"{time.time():.3f}-{device}.json"
            out.write_text(json.dumps(payload))
            print(f"push to {device}: {event['title']} -> {out}", flush=True)
            for udid in SIMCTL:
                subprocess.run(["xcrun", "simctl", "push", udid, native[device]["topic"], str(out)], check=False)

    apns.configured, apns.devices, apns.register, apns.unregister, apns.status = (
        lambda: None, devices, register, unregister, status)
    apns._wake = wake
    apns.widget_devices = lambda: devices(widget_path)
    apns.register_widgets = lambda device, token, env, topic: register(device, token, env, topic, "ios", widget_path)
    apns.unregister_widgets = lambda device: unregister(device, widget_path)
    apns.refresh_widgets = refresh_widgets
    return apns


SIMCTL: list[str] = []


# -- a reply, scripted --------------------------------------------------------------------------------------------------
ANSWER = """Here is what I found for **{ask}**.

- The ledger balances to the cent.
- Two accounts were rounded twice; both are fixed.

| Account | Before | After |
|---|---:|---:|
| Operating | 12,401.20 | 12,401.19 |
| Reserve | 3,050.00 | 3,050.00 |

- [x] reconcile October
- [ ] reconcile November

```python
def net_daily(rows):
    return round(sum(r.amount for r in rows), 2)
```

The summary is in `notes/docs/ledger.md`."""


# What must scroll and never widen the column (Review Focus 1), and every language that gets
# syntax colours, in one answer. Ask for "wide" to have it streamed; the seed has it as a finished answer too.
WIDE_LINE = "totals = " + " + ".join(f"account_{i:02d}.net_daily(rounded=True)" for i in range(12))
WIDE = f"""A table of twelve columns scrolls inside its block, and so does a long line of code.

| Account | Jan | Feb | Mar | Apr | May | Jun | Jul | Aug | Sep | Oct | Note |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Operating | 12,401.19 | 12,388.02 | 12,512.77 | 12,640.11 | 12,702.40 | 12,655.93 | 12,811.08 | 12,790.64 | 12,902.15 | 13,011.72 | rounded once, at the end |
| Reserve | 3,050.00 | 3,050.00 | 3,050.00 | 3,100.00 | 3,100.00 | 3,100.00 | 3,150.00 | 3,150.00 | 3,150.00 | 3,200.00 | topped up each quarter |

Short tables hug their text, and numbers line up on the right without being told to:

| Run | Tests | Failed |
|---|---|---|
| nightly | 412 | 0 |
| weekly | 1,208 | 3 |

```python
{WIDE_LINE}  # {len(WIDE_LINE)} characters
```

```swift
struct Ledger {{
    let name = "operating" // the main account
    func net(_ rows: [Row]) -> Int {{ rows.reduce(0) {{ $0 + $1.amount }} }}
}}
```

```bash
# rerun the report
for month in 09 10; do shaft report --month "2026-$month"; done
```

```sql
SELECT account, SUM(amount) FROM ledger WHERE month = 10 GROUP BY account; -- the close
```

```diff
@@ -1,2 +1,2 @@
-rounded twice
+rounded once
```

```json
{{"account": "reserve", "total": 3050.0, "closed": true}}
```

```
no language: plain text stays plain
```

> A quoted line from the plan, with `inline code` in it.

---

#### A small heading

Some `inline code`, a [link](https://example.com), **bold** and *emphasis* in one paragraph, which runs long enough to wrap across two lines at least on a phone.

1. first
2. second
"""


VOICE_ANSWER = "The garden gate is open. The lantern is beside the door."
VOICE_LONG = " ".join(f"Lantern number {i} lights the garden path." for i in range(1, 11))


class _VoiceAPI:
    """The fake upstream connection; the real web_chat._run reads its API-shaped SSE chunks."""

    status = 200

    def __init__(self, web_chat):
        self.chat = web_chat
        self.sock = self
        self.closed = threading.Event()

    def request(self, method, path, body, headers):
        self.body = json.loads(body)
        self.cid = headers["X-Shaft-Conversation"]

    def getresponse(self):
        return self

    def getheader(self, name, default=None):
        """The one header the relay reads: the conversation id the real API answers with (X-Shaft-Talk), so the
        thread records it as a real one does and its messages route to it."""
        return f"api-{self.cid[4:14]}" if name.lower() == "x-shaft-talk" else default

    def shutdown(self, how):
        self.closed.set()

    def close(self):
        self.closed.set()

    def __iter__(self):
        from supervisor.api import _chunk, _note

        def chunk(delta=None, **extra):
            return _chunk(self.cid, self.body["model"], delta or {}, **extra)

        def event(kind, **fields):
            return chunk(shaft_event={"type": kind, **fields})

        def take_interjections():
            # Like the agent, take messages at a step boundary, not while drafting its answer.
            with self.chat._lock(self.cid):
                reply = self.chat.load(self.cid)["reply"]
                return reply.get("interjections", 0)

        ask = next(m["content"] for m in reversed(self.body["messages"]) if m["role"] == "user").lower()
        heard = take_interjections()
        yield chunk({"role": "assistant", "content": ""})
        yield chunk({"reasoning_content": "model · thinking\n"})
        yield event("status", phase="model", detail="thinking")
        # a long think with nothing to say: the waiting sound; "slow minute" outlasts an iPhone's background time
        if "slow" in ask and self.closed.wait(60 if "slow minute" in ask else 4.5):
            return
        said = "[voice] " if self.body.get("cowork") else ""        # Co-work: each step says how it is delivered
        if "tool" in ask:
            narration = said + "I will check the garden notes."
            yield event("draft", text=narration)
            yield event("step_end", answer=False)
            yield chunk({"reasoning_content": narration + "\n"})
            yield event("said", text=narration)                 # as the API: the working line, whole
            for i, name in enumerate(("read_file", "web_search")):
                if i and self.closed.wait(0.3):
                    return
                yield chunk({"reasoning_content": _note({"type": "tool_start", "name": name})})
                yield event("tool_start", name=name)
                if self.closed.wait(1.5):
                    return
                yield chunk({"reasoning_content": _note({"type": "tool_end", "name": name, "ok": True})})
                yield event("tool_end", name=name, ok=True)
            heard = take_interjections()
        tone = "[tone: happy] " if self.body.get("tones") else ""   # its voice can express emotion: the first sentence
        answer = said + tone + ("Good night, until tomorrow. [end talk]" if "good night" in ask  # closes the conversation
                                else VOICE_LONG if "long" in ask else VOICE_ANSWER)
        pieces = [answer[i:i + 8] for i in range(0, len(answer), 8)]
        delay = 6 / (len(pieces) - 1) if "long" in ask else 0.08
        for i, piece in enumerate(pieces):
            if self.closed.is_set() or (i and self.closed.wait(delay)):
                return
            yield event("draft", text=piece)
        yield event("step_end", answer=True)
        yield chunk({"content": answer})
        yield chunk(finish="stop", interjections_heard=heard)
        yield b"data: [DONE]\n\n"


# Where a reply's time went (api.Timing), as the real API sends it in its last chunk: the seeded answer and every
# scripted typed reply carry it, so "⏱" shows under them.
TIMING = {"total_s": 119.0, "waited_s": 44.0, "waited": [{"for": "another thread «Mail»", "s": 44.0}],
          "startup_s": 1.0, "prompt_s": 8.0, "memory_s": 2.0, "model_s": 46.0, "model_calls": 9, "first_token_s": 3.2,
          "first_token_median_s": 1.1, "tools_s": 13.0,
          "tools": [{"name": "commit_to", "s": 5.0, "n": 1}, {"name": "run", "s": 4.0, "n": 4}], "finish_s": 3.0,
          "other_s": 2.0}


def _start(web_chat, cid: str) -> None:
    relay = web_chat.Relay(cid)
    web_chat._relays[cid] = web_chat._streams[cid] = relay
    if web_chat.spoken(web_chat.load(cid)):
        target, args = web_chat._run, (relay,)
    else:
        target, args = _run, (web_chat, relay)
    threading.Thread(target=target, args=args, daemon=True, name=f"fake-{cid}").start()


def _run(web_chat, relay) -> None:
    cid = relay.cid
    with web_chat._lock(cid):
        chat = web_chat.load(cid)
    ask = next((t.get("shown") or t["content"] for t in reversed(chat["turns"]) if t["role"] == "user"), "")
    slow = "slow" in ask.lower()
    steps = ["read_file notes/docs/ledger.md", "run tests: 412 passed", "write notes/docs/ledger.md",
             "check the October totals"]
    # Its working lines (api.INTERIM_NOTE), by the step they come before: what it says it is about to do
    lines = {0: "I'll read the ledger first, then run the tests.", 2: "Tests pass; now I'm updating the ledger."}
    answer = WIDE if "wide" in ask.lower() else ANSWER.format(ask=(ask.splitlines() or ["your message"])[-1][:60])
    for c in chat["reply"].get("comment_ids", []):      # it answers the comments it was sent, as an instance does
        answer += f"\n\n### {c}\nDone: I reworded that passage."
    words = answer.split(" ")
    activity, said, working = [], "", []
    heard = chat["reply"].get("interjections", 0)
    ticks = 60 if slow else 10
    for i in range(ticks):
        time.sleep(1.0)
        if relay.stopped:
            break
        if i in lines:
            working.append(lines[i])
            activity.append(lines[i])
        if i < len(steps):
            activity.append(steps[i])
        if i >= 3:
            said = " ".join(words[: int(len(words) * (i - 2) / (ticks - 3))])
        with web_chat._lock(cid):
            chat = web_chat.load(cid)
            if not chat or chat.get("state") != "replying":   # gone (deleted, or its test's folder removed) or done
                return
            chat["reply"].update(activity=activity, answer=said, said=working)
            heard = chat["reply"].get("interjections", 0)
            web_chat.save(chat)
    error = None if relay.stopped or "fail" not in ask.lower() else "CloudError: OpenRouter HTTP 502 (tools_ran=false)"
    final = "" if error else (said if relay.stopped else answer)
    with web_chat._inst_lock(chat["instance"]):
        web_chat._finish(relay, final, activity, error, heard, status=502 if error else 200, tools=False,
                         timing=None if error else TIMING)


# -- the seed -----------------------------------------------------------------------------------------------------------
def _pdf(path: Path) -> int:
    """A three-page form to write on; its last page is stored turned, as scans often are."""
    kids, objects = [], [b"<</Type/Catalog/Pages 2 0 R>>", b"", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for k, (title, turn) in enumerate((("Supply agreement", 0), ("Terms", 0), ("Site plan", 90)), 1):
        lines = "".join(f"0 -28 Td (Clause {k}.{n}: an invented line to read and mark.) Tj " for n in range(1, 13))
        text = (f"BT /F 24 Tf 60 760 Td ({title}) Tj /F 12 Tf {lines}ET 60 120 m 300 120 l S "
                "BT /F 10 Tf 60 104 Td (Signature) Tj ET").encode()
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(text), text))
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Rotate %d/Contents %d 0 R"
                       b"/Resources<</Font<</F 3 0 R>>>>>>" % (turn, len(objects)))
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(kids), b" ".join(kids))
    data, at = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        at.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in at)
    data += (b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n"
             % (len(at) + 1, table, len(at) + 1, len(data)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return len(data)


def _png(path: Path) -> int:
    """A real 320x200 PNG (a gradient) made with the stdlib, so the app's thumbnail has something to show."""
    import zlib
    w, h = 320, 200
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in (40 + x * 180 // w, 90 + y * 120 // h, 160))
                    for y in range(h))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return len(data)


def _seed_cycles(base: Path, now: datetime) -> None:
    """Only Tundra has cycle records; Wisp keeps the Cycles empty states."""
    root = base / "instances" / "tundra"
    episodes = root / "memory" / "episodes"
    episodes.mkdir(parents=True, exist_ok=True)
    end = now.replace(hour=9, minute=0, second=0)
    records = [
        {"kind": "live", "ts": end.isoformat(),
         "run_started": (end - timedelta(seconds=90)).isoformat(),
         "intent": {"goal": "Riconciliare il registro", "success_criterion": "I totali coincidono",
                    "origin": "operator", "confidence": 80, "predictions": ["Nessuna differenza"]},
         "finish": {"criterion_met": "yes", "what_happened": "Ho corretto due arrotondamenti.",
                    "delivered_via": "web_document",
                    "doubts": [{"step": 1, "what": "Manca la verifica di novembre."}],
                    "unfinished": ["Pubblicare novembre"],
                    "next_action": {"action": "Controllare novembre", "revise_if": "Arrivano nuovi dati"}},
         "project_usage": {"usd": 0.04}, "ended_by": "finish_cycle", "tools": []},
        {"kind": "live", "ts": (end - timedelta(hours=1)).isoformat(),
         "intent": {"goal": "Controllare i conti", "origin": "self"},
         "finish": {"criterion_met": "partial", "what_happened": "Mancano due ricevute."}, "tools": []},
        {"kind": "live", "ts": (end - timedelta(days=1)).isoformat(),
         "intent": {"goal": "Leggere le ricevute"}, "ended_by": "limit", "tools": []},
        {"kind": "sleep", "ts": (end - timedelta(days=1, hours=1)).isoformat(),
         "content": "## Riposo\n\nHo rivisto il lavoro di ieri.", "ended_by": "sleep", "tools": []},
    ]
    for days_ago in range(2, 8):
        records.append({
            "kind": "live", "ts": (end - timedelta(days=days_ago)).isoformat(),
            "intent": {"goal": f"Verificare il registro, giorno {days_ago}"},
            "ended_by": "limit", "tools": [],
        })
    by_day = {}
    for record in records:
        by_day.setdefault(record["ts"][:10], []).append(record)
    for day, rows in by_day.items():
        (episodes / f"{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reversed(rows)))
    (root / "self").mkdir(exist_ok=True)
    (root / "self" / "goals.md").write_text("# Obiettivi\n\nConsegnare un registro verificabile.\n")
    (root / "notes" / "queue.json").write_text(json.dumps([
        {"id": 1, "task": "Controllare novembre", "due_at": end.date().isoformat(), "status": "open"},
        {"id": 2, "task": "Inviare il riepilogo", "due_at": "", "status": "open"},
        {"id": 3, "task": "Rivedere le ricevute", "due_at": "dopo la revisione", "status": "open"},
    ]))
    (root / "memory" / "commitments.jsonl").write_text(json.dumps({
        "event": "made", "id": "c1105-0900-1", "at": end.isoformat(), "source": "cycle",
        "promise": "Inviare il registro", "criterion": "Registro consegnato", "made_to": "operator",
        "due": (end + timedelta(days=1)).isoformat(),
    }) + "\n" + json.dumps({
        "event": "made", "id": "c1105-0900-2", "at": end.isoformat(), "source": "cycle",
        "promise": "Rivedere i controlli", "criterion": "Controlli documentati", "made_to": "self",
        "due": (end + timedelta(days=2)).isoformat(),
    }) + "\n")
    (root / "memory" / "journal.md").write_text(
        f"## {end:%Y-%m-%d %H:%M} — Sleep\n\n**How I will improve:** controllare prima i totali.\n\n"
        "*Consolidation actions:* nessuna.\n")
    judgments = base / "sup" / "judgments"
    judgments.mkdir(exist_ok=True)
    (judgments / "tundra.jsonl").write_text(json.dumps({
        "episode_ts": end.isoformat(), "criterion_met": "partial", "claim_supported": False,
        "first_error": "Manca la verifica di novembre.",
        "reasoning": "Manca la verifica di novembre.", "judge": "fixture judge",
    }) + "\n")


def _seed_jobs(base: Path, now: datetime) -> None:
    from supervisor import jobs
    root = base / "instances" / "tundra"
    for plugin, description, schedule in (
        ("watch", "Controllare le nuove ricevute.", {"every_minutes": 10, "can_wake": True}),
        ("daily", "Aggiornare il riepilogo giornaliero.", {"every_minutes": 1440, "publishes": {"notes/x.md": "x.md"}}),
    ):
        folder = root / "plugins" / plugin
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "main.py").write_text("def run(): return ''\n")
        (folder / "plugin.json").write_text(json.dumps({"name": plugin, "description": description, "schedule": schedule}))
    declared, _ = jobs.declared("tundra", root, committed=True)
    hashes = {job["plugin"]: job["hash"] for job in declared}
    watch_at = (now - timedelta(minutes=3)).isoformat()
    daily_at = (now - timedelta(hours=2)).isoformat()
    daily_before = (now - timedelta(hours=26)).isoformat()
    daily_ok = (now - timedelta(hours=50)).isoformat()
    error = "exit 1: Could not read the latest receipts"
    folder = base / "sup" / "jobs"
    folder.mkdir(exist_ok=True)
    _write_json(folder / "state.json", {"jobs": {"tundra": {
        "watch": {"hash": hashes["watch"], "last_start": watch_at, "last_ok": watch_at, "fails": 0},
        "daily": {"hash": hashes["daily"], "last_start": daily_at, "last_ok": daily_ok, "fails": 2, "last_error": error},
    }}})
    rows = [
        {"plugin": "daily", "ts": daily_ok, "exit": 0, "seconds": 8.2, "published": ["notes/x.md"]},
        {"plugin": "daily", "ts": daily_before, "exit": 1, "seconds": 2.1, "error": error},
        {"plugin": "daily", "ts": daily_at, "exit": 1, "seconds": 2.5, "error": error},
        {"plugin": "watch", "ts": (now - timedelta(minutes=13)).isoformat(), "exit": 0, "seconds": 1.4},
        {"plugin": "watch", "ts": watch_at, "exit": 0, "seconds": 1.2, "delivered": True, "wake": True},
    ]
    (folder / "tundra.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))


def _invite_approval(name: str, title: str) -> dict:
    from supervisor import actions, calendar, calendar_proposals
    start = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
    before = {"id": "fixture-event", "summary": title, "etag": '"fixture-event"',
              "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
              "organizer": {"email": ME, "self": True}}
    grant = {"account": "example", "calendar": "primary", "name": "Primary"}
    guest = "guest@example.com"
    action = actions.begin(name, "calendar_move", "staged", calendar=True)
    request = {"method": "PATCH", "path": calendar._path(grant["calendar"], "events", before["id"]),
               "body": {"attendees": [{"email": guest}]}, "etag": before["etag"], "sendUpdates": "all",
               "action": action["id"], "action_class": action["class"]}
    return calendar_proposals.create(name, "calendar_move", grant, "example/Primary", request,
                                     f"Invite {guest} to {title}", [guest], before)


def seed(base: Path, web, web_chat, messages) -> None:
    from supervisor import (allowances, archive, archive_access, calendar_proposals, core, doc_comments, doc_lead,
                            event_threads, feedback, reminder_threads, reminders)
    if (base / "seeded").exists():
        return
    inst = base / "instances"
    now = datetime.now().replace(microsecond=0)

    def ts(minutes_ago: float) -> str:
        return (now - timedelta(minutes=minutes_ago)).isoformat()

    def msg(t, file, text, frm, to, read, **extra):
        row = {"ts": t, "from": frm, "to": to, "kind": extra.pop("kind", "message"), "file": file, "text": text, **extra}
        with (base / "sup" / "messages.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        if not read:
            box = base / "sup" / "operator-inbox" if to == "operator" else inst / to / "inbox"
            box.mkdir(parents=True, exist_ok=True)
            (box / file).write_text(text)

    _seed_cycles(base, now)
    _seed_jobs(base, now)
    # Seed a simulated use without contacting a host.
    job = {"kind": "run", "command": "uptime", "input": ""}
    allowances.create("tundra", {"id": "fixture-uptime", "app": "ssh", "conversation": "h-example",
                                 "label": "Example box", "job": job, "allow": allowances.terms()})
    allowances.take("tundra", "ssh", "h-example", job)
    # a tailnet grant with a key that names its host, and one with none (Access › Tailnet hosts)
    core.store_secret(inst / "tundra", "lab-readonly", "fixture-not-a-secret", ["lab.tail-net.ts.net"])
    (base / "sup" / "settings.env").write_text(
        'SHAFT_TAILNET_GRANTS={"tundra": ["lab.tail-net.ts.net:443", "nas.tail-net.ts.net:8443"]}\n')

    size = _png(inst / "tundra" / "attachments" / "ci-run.png")
    (inst / "tundra" / "attachments" / "totals.csv").write_text("account,total\noperating,12401.19\nreserve,3050.00\n")
    report = "# October report\n\n**Net** totals, rounded *once*.\n\n- [x] operating\n- [ ] reserve\n\n| account | total |\n" \
             "| --- | ---: |\n| operating | 12401.19 |\n\n```python\nprint(sum(totals))\n```\n"
    (inst / "tundra" / "attachments" / "report.md").write_text(report)
    private_notes = inst / "tundra" / "notes" / "private"
    private_notes.mkdir(exist_ok=True)
    (private_notes / "Presentation.txt").write_text("October reconciliation summary.\n")
    docs_dir = inst / "tundra" / "notes" / "docs"
    (docs_dir / "ledger.md").write_text(
        "# Ledger\n\nNet daily totals are rounded once, at the end.\n\n## October\n\n| Account | Total |\n|---|---:|\n"
        "| Operating | 12,401.19 |\n| Reserve | 3,050.00 |\n\n- [x] reconcile\n- [ ] publish\n")
    (docs_dir / "plans").mkdir(exist_ok=True)
    (docs_dir / "plans" / "q4.md").write_text("# Q4 plan\n\nShip the nightly report.\n")
    (inst / "wisp" / "notes" / "docs" / "garden.md").write_text("# Garden\n\nWater the basil.\n")

    doc = archive.add("wisp", "garden.md")
    archive_access.create_section("Reference")
    sha = archive.read(doc)["sha"]
    doc_lead.propose("wisp", archive.generation("wisp"), "garden.md", doc,
                     b"# Garden\n\nWater the basil. Check the soil first.\n", sha, sha, "asks", by="tundra")

    cid = "web-3f9a1c0d7e2b4a65"
    yesterday = "web-77ab02c4e9d15f30"
    web_chat.save({"id": yesterday, "instance": "tundra", "login": ME, "created": ts(60 * 26), "state": "ended",
                   "ended": ts(60 * 25), "reply": None, "turns": [
                       {"role": "user", "ts": ts(60 * 26), "content": "What did the October close look like?",
                        "shown": "What did the October close look like?\nAnd September?"},
                       {"role": "assistant", "ts": ts(60 * 25.9), "content": "October closed **clean**.",
                        "activity": ["read_file notes/docs/ledger.md"]}]})
    turns = [
        {"role": "user", "ts": ts(60 * 24), "content": "Morning: is the nightly job green?",
         "shown": "Morning: is the nightly job green?", "mid": "seed-0"},
        {"role": "assistant", "ts": ts(60 * 23.9), "content": "Yes — all **412** tests pass.",
         "activity": ["run tests: 412 passed"], "timing": {**TIMING, "web_s": 121.0},
         "spoken": {"text": "Yes — all", "chars": len("Yes — all"), "exact": False, "why": "speech",
                    "at": ts(60 * 23.9)}},
        {"role": "user", "ts": ts(30), "content": "x",
         "shown": "> Ship the ledger fix today?\n\nYes, once the tests pass. This is the failing run:",
         "mid": "seed-1", "attachments": [{"name": "ci-run.png", "path": "instances/tundra/attachments/ci-run.png",
                                            "bytes": size}]},
        {"role": "assistant", "ts": ts(28), "content": ANSWER.format(ask="the failing run"),
         "activity": ["read_file notes/docs/ledger.md", "run tests: 412 passed"],
         "docs": [{"path": "ledger.md", "created": False}], "answered": [{"id": "c1", "doc": "ledger.md"}]},
        {"role": "user", "ts": ts(20), "content": "again", "shown": "Rerun the report for October.", "retried": True},
        {"role": "assistant", "ts": ts(19.5), "content": "", "note": "error: CloudError: OpenRouter HTTP 502",
         "note_kind": "model", "note_retry": True, "retry_text": "Rerun the report for October.", "retried": True},
        {"role": "user", "ts": ts(19), "content": "Rerun the report for October.",
         "shown": "Rerun the report for October.", "mid": "seed-2", "edits": ["ledger.md"]},
        {"role": "assistant", "ts": ts(18), "content": "Done: October is rerun and **214** accounts reconciled.\n\n"
                    "[Presentation](/i/tundra/file?path=notes/private/Presentation.txt&open=1) and "
                    "[Report](/i/tundra/file?path=attachments/report.md).",
         "activity": ["run report --month 2026-10"]},
        {"role": "user", "ts": ts(11), "content": "Show me everything that has to scroll.",
         "shown": "Show me everything that has to scroll.", "mid": "seed-w"},
        {"role": "assistant", "ts": ts(10.5), "content": WIDE, "activity": ["read_file notes/docs/ledger.md"]},
        {"role": "user", "ts": ts(10), "content": "And November?", "shown": "And November?", "mid": "seed-3"},
        {"role": "assistant", "ts": ts(9.5), "content": "", "note": "error: CloudError: OpenRouter HTTP 502",
         "note_kind": "model", "note_retry": True, "retry_text": "And November?"},
    ]
    web_chat.save({"id": cid, "instance": "tundra", "login": ME, "created": ts(60 * 24), "state": "idle",
                   "reply": None, "turns": turns})
    due = now.astimezone().isoformat()
    reminder = reminders.create("tundra", "Recheck the reconciliation summary",
                                (now.astimezone() + timedelta(minutes=5)).isoformat(), by="tundra",
                                body="Compare the totals in the reconciliation summary with the latest ledger export.\n"
                                     "Check the entries posted after the last review.\n"
                                     "Look for transfers that appear on both sides.\n"
                                     "Record any differences before closing the report.\n"
                                     "https://www.example.com/reports/monthly-reconciliation-summary")
    with reminders._store(write=True) as rows:
        rows[reminder["id"]].update(due_at=due, fired_for=due, told_for=due)
    with reminder_threads._locked("tundra") as entries:
        entries[reminder["id"]] = {"cid": cid, "title": reminder["title"], "opened": due, "fired": [due]}
    reminders.create(None, "Review the filing checklist", None, by="operator")
    # The fixture inherits the real location and location/car routes. Seed reminders for both moments.
    reminders.create_moment("tundra", "Return the visitor badge", moment="leave", notify_operator=True,
                            at_place=reminders.place(45.46, 9.19, 200, "the conference center"))
    reminders.create_moment("tundra", "Pick up the parcel on the way home", moment="car", at_place=None,
                            notify_operator=True)
    with mock.patch.object(calendar_proposals, "_notify"), mock.patch.object(calendar_proposals, "_outcome"):
        _invite_approval(INSTANCES[0], "Planning call")
        decided = _invite_approval(INSTANCES[1], "Project review")
        calendar_proposals.decide(decided["id"], True)
    msg(ts(15), "seed-from-tundra-q.md", "Should the nightly report keep the **per-account** lines?", "tundra",
        "operator", False, kind="question",
        choices={"options": [{"label": "Keep them", "detail": "Show each account in the report"},
                             {"label": "Totals only", "detail": None}], "multiple": False})
    # Spaces distinguish the raw sent.file identity from the URL-encoded feed key.
    files = [{"name": "totals.csv", "path": "instances/tundra/attachments/totals.csv", "bytes": 51},
             {"name": "report.md", "path": "instances/tundra/attachments/report.md", "bytes": len(report)},
             {"name": "ci-run.png", "path": "instances/tundra/attachments/ci-run.png", "bytes": size},
             {"name": "agreement.pdf", "path": "instances/tundra/attachments/agreement.pdf",
              "bytes": _pdf(inst / "tundra" / "attachments" / "agreement.pdf")}]
    # The broker logs the text with its file list appended: no client may show those paths.
    msg(ts(14), "seed from tundra m.md", "The totals, as a file:" + messages.attachment_lines(files, "path"), "tundra",
        "operator", True, attachments=files)
    # The real feed derives cancellable/cancelled from the inbox file and cancellation ledger.
    msg(ts(12), "seed-from-operator-b.md", "Look at the March reconciliation when you have time.", "operator",
        "tundra", False, via=messages.BACKGROUND, mid="seed-b")
    msg(ts(11), "seed-next-cycle-cancel.md", "Recheck the summary next cycle.", "operator",
        "tundra", False, via=messages.BACKGROUND, thread=cid)
    # Its cycle's answer to work left in this thread, as the broker records one (`thread`, no talk): "⏾ from its cycle"
    msg(ts(8), "seed-from-tundra-cycle.md", "March reconciles: 3 lines moved.", "tundra", "operator", True,
        talk=None, thread=cid)
    # An answer for a thread that had ended: in From, "re: «title»" opening that earlier chat
    msg(ts(7), "seed-from-tundra-re.md", "September closed clean too.", "tundra", "operator", True,
        talk=None, re=yesterday)
    with feedback.FILE.open("a") as f:
        f.write(json.dumps({"ts": ts(17), "event": "rated", "id": "f-" + "6a0c2e4b8d1f3a5c7e9b0d2f", "instance": "tundra",
                            "login": ME, "target": {"kind": "chat", "chat": cid, "k": 7}, "thumb": "up",
                            "reason": "Exactly the summary I wanted", "reply_ts": turns[7]["ts"],
                            "reply_sha": "0" * 64}) + "\n")
    doc_comments.add_thread("tundra", "p-1e2d3c4b5a697887", "ledger.md",
                            {"exact": "rounded once, at the end", "prefix": "Net daily totals are ", "suffix": ".",
                             "start": 28},
                            __import__("hashlib").sha256((docs_dir / "ledger.md").read_bytes()).hexdigest(),
                            "Per account or overall?")
    doc_comments.mark_sent("tundra", "p-1e2d3c4b5a697887", f"{cid}#2")
    doc_comments.reply("tundra", "p-9a8b7c6d5e4f3021", "c1", "Per account, then summed.", "tundra")

    web_chat.save({"id": "web-00000000000000a1", "instance": "wisp", "login": ME, "created": ts(90), "state": "idle",
                   "reply": None, "turns": [
                       {"role": "user", "ts": ts(90), "content": "Water the basil?", "shown": "Water the basil?",
                        "mid": "seed-wisp"},
                       {"role": "assistant", "ts": ts(89), "content": "Watered. The soil was *dry*."}]})
    event_title = "Quarterly review with Ann"
    event_chat = web_chat.new_thread("ada", ME, event_title)
    start = now.astimezone() + timedelta(hours=2)
    with event_threads._locked("ada") as state:
        state["events"]["fixture-quarterly-review"] = {
            "cid": event_chat["id"], "title": event_title, "start": start.isoformat(),
            "end": (start + timedelta(hours=1)).isoformat(), "cancelled": False, "link": None,
        }
    core.set_event_threads_enabled("ada", True)
    (base / "state.json").write_text(json.dumps({
        "tundra": {"state": "in a cycle", "since": now.strftime("%H:%M"), "model": "cloud claude-sonnet-5",
                   "usd_today": 0.42, "goal": "Controllare novembre", "next_check": "18:30",
                   "next_cycle": "a cycle is running and read its inbox when it began: this starts the next one once it ends"},
        "wisp": {"state": "idle", "model": "qwen3.6-35b", "next_cycle": "for wisp's next cycle, which this starts now"},
        "ada": {"state": "sleeping", "since": "until 18:30", "model": "qwen3.6-35b"}}, indent=1))
    # The Usage pane (usage.py): tundra on the cloud model, earlier on a Codex plan; ada's calls on the
    # Codex plan, and the plan's 5-hour and weekly windows as the runner saves them. Instances start on the cloud model.
    # Rows say whom they served (Broker.usage_source); a few of ada's older ones say nothing (unattributed).
    from supervisor import cloudllm
    cloud = cloudllm.CLOUD_MODELS[0]
    with (base / "sup" / "cloud_usage.jsonl").open("a") as f:
        for name, model, minutes, tokens_in, cached, out, usd, source in (
                ("tundra", cloud, 30, 48_000, 40_000, 900, 0.0123, "conversation"),
                ("tundra", cloud, 90, 52_000, 44_000, 1_200, 0.0141, "autonomous"),
                ("tundra", cloud, 3 * 1440, 61_000, 50_000, 2_000, 0.0188, "autonomous"),
                ("tundra", "codex/gpt-6.2-sol", 9 * 1440, 70_000, 60_000, 400, None, "conversation"),
                ("ada", "codex/gpt-6.2-sol", 20, 97_235, 48_384, 225, None, "conversation"),
                ("ada", "codex/gpt-6.2-sol", 21, 0, 0, 0, None, "conversation"),   # a turn's parallel tool call
                ("ada", "codex/gpt-6.2-sol", 2 * 1440, 54_057, 51_456, 257, None, "autonomous")):
            f.write(json.dumps({"ts": ts(minutes), "instance": name, "model": model, "input_tokens": tokens_in,
                                "output_tokens": out, "cached_input_tokens": cached, "usd": usd,
                                "unpriced": usd is None, "seconds": 5.0, "stop_reason": "tool_calls",
                                "error": None, "source": source}) + "\n")
        # Thirty days of a busier history for ada, so the Usage pane's charts have a shape: a plan model most days,
        # a cheap cloud model on some, a third now and then, a few failures, quiet weekends.
        import random
        rng = random.Random(7)
        for day in range(1, 30):
            weekend = (now - timedelta(days=day)).weekday() >= 5
            for k in range(rng.randint(1, 3) if weekend else rng.randint(4, 12)):
                model = "codex/gpt-6.2-sol" if k % 4 else (cloud if day % 3 else "openrouter/deepseek/deepseek-v4.1-flash")
                prompt = rng.randint(40_000, 120_000)
                f.write(json.dumps({"ts": ts(day * 1440 + rng.randint(0, 600)), "instance": "ada", "model": model,
                                    "input_tokens": prompt, "output_tokens": rng.randint(100, 3_000),
                                    "cached_input_tokens": int(prompt * rng.uniform(0.55, 0.97)),
                                    "usd": None if model.startswith("codex/") else round(prompt * 2e-7, 6),
                                    "unpriced": model.startswith("codex/"), "seconds": round(rng.uniform(2, 40), 1),
                                    "stop_reason": "tool_calls",
                                    "error": "timeout" if rng.random() < 0.06 else None,
                                    **({} if day > 25 else {"source": "conversation" if k % 3 == 0 else "autonomous"})})
                        + "\n")
        for hour in range(1, 20, 2):
            f.write(json.dumps({"ts": ts(hour * 60 + 5), "instance": "ada", "model": "codex/gpt-6.2-sol",
                                "input_tokens": 60_000 + hour * 1_000, "output_tokens": 400,
                                "cached_input_tokens": 50_000, "usd": None, "unpriced": True, "seconds": 8.0,
                                "stop_reason": "tool_calls", "error": None}) + "\n")
    later = (now + timedelta(hours=3)).timestamp()
    (base / "sup" / "codex_rate.json").write_text(json.dumps({
        "used_percent": 23, "window_mins": 10080, "resets_at": (now + timedelta(days=4)).timestamp(),
        "windows": [{"used_percent": 41, "window_mins": 300, "resets_at": later},
                    {"used_percent": 23, "window_mins": 10080, "resets_at": (now + timedelta(days=4)).timestamp()}]}))
    (base / "seeded").write_text(now.isoformat())


def _rich_answer(k: int) -> str:
    """An answer the size and shape of a real one (about 2 KB: a heading, paragraphs, a list, every fourth a code block,
    every sixth a table), for `act rich`."""
    parts = [f"## Step {k}", "The ledger was read again from the start, and the totals now match the bank's own "
             f"statement for run {k}. **Two** rows had swapped dates; they are fixed in `notes/docs/ledger.md`, and the "
             "[summary](notes/docs/summary.md) says what moved and why.",
             "\n".join(f"- Item {i}: the {('first', 'second', 'third', 'fourth', 'fifth')[i]} check passed after the "
                       "rounding moved to the end of the sum, where it belongs." for i in range(5)),
             "What is left is the reserve account, which still rounds each month. That one waits for your word, since "
             "it changes the numbers you already sent on. " * 2]
    if k % 4 == 1:
        parts.append("```python\n" + "\n".join(f"total_{i} = sum(row.amount for row in rows if row.day <= day_{i})"
                                                for i in range(8)) + "\n```")
    if k % 6 == 1:
        parts.append("| Account | Before | After | Note |\n|---|---:|---:|---|\n" + "\n".join(
            f"| acct-{i} | {1000 + i * 37:,}.00 | {1000 + i * 37 + 3:,}.00 | rounded once |" for i in range(6)))
    return "\n\n".join(parts)


_CARD_BODY = """| Book | Price | Link |
|---|---:|---|
| The Paper Garden | 14.00 | [Open](https://example.com/a) |
| A Map of Small Rivers | 18.50 | [Open](https://example.com/b) |
| Night Trains | 11.00 | [Open](https://example.com/c) |"""


# -- the commands -------------------------------------------------------------------------------------------------------
def _preview_gmail_link(message_id):
    return f"https://mail.google.com/mail/?authuser=operator%40example.com#all/{message_id}"


def _mail_preview_fixture(url, brief):
    match = re.fullmatch(r"https://mail\.google\.com/mail/\?authuser=operator%40example\.com#all/([0-9a-f]{6,32})",
                         url or "") if isinstance(url, str) else None
    if not match or not isinstance(brief, bool):
        return 400, {"code": "bad_link", "message": "This Gmail link could not be read."}
    message_id = match[1]
    if message_id == "e00005":
        return 409, {"code": "refused", "message": "This account has not been shared with the instance."}

    def message(id, name, address, day, snippet, *, html=None, text=None, styled=False, remote=False,
                mine=False, attachments=()):
        return {"id": id, "from": {"name": name, "address": address}, "to": "operator@example.com", "cc": "",
                "date": f"2026-12-{day}T09:30:00+01:00", "mine": mine, "snippet": snippet,
                "html": html, "text": text, "styled": styled, "remote_images": remote, "cut": False,
                "attachments": list(attachments)}

    if message_id == "e00001":
        subject, thread = "Ceramics class", "e00001"
        messages = [message(thread, "Nora Example", "nora@example.com", 26, "Bring an apron on Thursday.",
                            text="Bring an apron on Thursday. See https://classes.example/ceramics for details.",
                            attachments=[{"name": "Materials.pdf", "type": "application/pdf", "size": 1536}])]
    elif message_id == "e00002":
        subject, thread = "The winter garden", "e00002"
        html = ('<table style="width:820px;background:#edf6ec;color:#183016"><tr><td>'
                '<h1>The winter garden</h1><p>Seed swaps start in January.</p>'
                '<img src="https://garden.example/winter.jpg" alt="The winter garden">'
                '<img src="https://garden.example/pixel.gif" alt="">'
                '<p><a href="https://garden.example/seeds">See the seed list</a></p>'
                '</td></tr></table>')
        messages = [message(thread, "Garden Letter", "letter@garden.example", 27, "Seed swaps start in January.",
                            html=html, styled=True, remote=True)]
    elif message_id == "e00006":
        subject, thread = "Stall prices", "e00006"
        row = "".join(f'<td style="width:240px">Week {week}: {week * 3}.50</td>' for week in range(1, 13))
        messages = [message(thread, "Market Example", "market@example.com", 28, "Prices for the next twelve weeks.",
                            html=f'<p>Prices for the next twelve weeks.</p><table style="width:2900px"><tr>{row}</tr></table>')]
    elif message_id in {"e00003", "e00031", "e00032"}:
        subject, thread = "Meet at the library", "e00003"
        messages = [
            message(thread, "Rae Example", "rae@example.com", 27, "Can we meet on Tuesday?",
                    text="Can we meet on Tuesday?"),
            message("e00031", "Operator Example", "operator@example.com", 28, "Tuesday at ten works.", mine=True,
                    text="Tuesday at ten works."),
            message("e00032", "Rae Example", "rae@example.com", 29, "See you by the front desk.",
                    html="<p>See you by the front desk.</p><details><summary>Quoted history</summary>"
                         "<blockquote>Tuesday at ten works.<blockquote>Can we meet on Tuesday?</blockquote>"
                         "</blockquote></details>"),
        ]
    else:
        return 404, {"code": "not_found", "message": "This email is no longer available."}

    target = next(row for row in reversed(messages) if not row["mine"]) if message_id == thread else next(
        row for row in messages if row["id"] == message_id)
    if brief:
        messages = [{**target, "html": None, "text": None}]
    return 200, {"mail_preview": {"account": "example", "address": "operator@example.com",
                                   "thread": thread, "url": _preview_gmail_link(thread), "subject": subject,
                                   "target": target["id"], "omitted": 0, "messages": messages}}


def _map_points(points):
    """Encode the invented route lines at precision 5, in [lat, lon] order."""
    previous = [0, 0]
    encoded = []
    for point in points:
        current = [round(value * 100000) for value in point]
        for value, before in zip(current, previous):
            delta = (value - before) << 1
            if delta < 0:
                delta = ~delta
            while delta >= 32:
                encoded.append(chr((delta & 31 | 32) + 63))
                delta >>= 5
            encoded.append(chr(delta + 63))
        previous = current
    return "".join(encoded)


def _act_map(base, web_chat, name, with_stops):
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    start, end = [44.506, 11.3427], [44.1586, 10.9746]

    def place(name, point, address=None):
        return {"id": None, "name": name, "address": address, "lat": point[0], "lon": point[1],
                "phone": None, "url": None, "here": False}

    paths = [
        [start, [44.475, 11.274], [44.398, 11.244], [44.332, 11.206], [44.285, 11.138], [44.22, 11.06], end],
        [start, [44.456, 11.37], [44.398, 11.319], [44.329, 11.27], [44.263, 11.17], [44.21, 11.07], end],
        [start, [44.52, 11.27], [44.42, 11.13], [44.326, 11.053], [44.238, 10.991], end],
    ]
    roads = [{"name": title, "distance_m": distance, "duration_s": duration, "tolls": False,
              "points": _map_points(points), "via": [points[2]] if index else []}
             for index, (title, distance, duration, points) in enumerate(zip(
                 ["SS64", "Via Pianoro", "Via Bazzano"], [59700, 71000, 68400], [3800, 4500, 4250], paths))]
    stops = []
    if with_stops:
        # One name, as a chain's branches have: only the address tells them apart.
        for index, (address, hours, point) in enumerate([
            ("Example Street 1, Sasso Marconi", "open until 19:05", [44.399, 11.253]),
            ("Example Street 2, Marzabotto", "open until 13:35", [44.331, 11.2]),
            ("Example Street 3, Vergato", None, [44.284, 11.115]),
        ]):
            stops.append({"place": place("Example Post Office", point, address), "detour_s": 180 + 60 * index,
                          "arrive_at": (datetime.now().astimezone() + timedelta(minutes=15 * (index + 1))).isoformat(),
                          "hours": hours, "note": None})
    chat = web_chat.from_chat(name, ME, create=True)
    row = {"id": "m-" + os.urandom(4).hex(), "title": "Bologna to Porretta Terme", "mode": "car",
           "created": now, "computed_at": now, "start": place("Bologna Centrale station", start),
           "end": place("Porretta Terme station", end), "via": [], "private": False, "road": 0, "usual": None,
           "roads": roads, "stops": stops, "shown": {"cid": chat["id"], "at": now}}
    path = base / "sup" / "maps" / f"{name}.json"
    data = _read_json(path)
    data.setdefault("usual", [])
    data["maps"] = (data.get("maps", []) + [row])[-200:]
    _write_json(path, data)
    web_chat.save({**chat, "turns": chat["turns"] + [
        {"role": "assistant", "ts": now, "content": "Here are three possible stops." if with_stops else "Here are three possible routes.",
         "maps": [row["id"]]}]})


def _check_work_paths(base: Path, name: str, now: datetime, *, include_setup=False) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name):
        raise SystemExit("work needs an existing fixture instance")
    root = base / "instances" / name
    sup = base / "sup"
    index = sup / "episode-index" / name
    paths = [root / "shaft", root / "notes/docs/example-work.md", root / "memory/commitments.jsonl",
             sup / "messages.jsonl", sup / "supervisor.log", index]
    for minutes in (5, 15):
        at = now - timedelta(minutes=minutes)
        paths.append(sup / "operator-inbox" / f"{at:%Y%m%d-%H%M%S}-000000-from-{name}.md")
    for folder in ("work", "waits", "web/thread-groups", "web/work-groups"):
        path = sup / folder / f"{name}.json"
        paths += [path, path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")]
        if folder != "web/thread-groups":
            paths.append(path.with_suffix(".lock"))
    if include_setup:
        voice_lock = hashlib.sha1(str(sup / "voices.json").encode()).hexdigest()[:16]
        paths += [base / "template/drive.md", base / "zonos/gguf/steer.gguf", sup / "voices.json",
                  sup / "locks" / f"config-{voice_lock}.lock"]
        for instance in INSTANCES:
            folder = base / "instances" / instance
            paths += [folder / relative for relative in ("shaft/config.py", ".git", "notes/docs", "inbox", "config.env")]
        for path in [sup / "speech.json", *(sup / "services" / f"{service}.json" for service in ("api", "scheduler", "web"))]:
            paths += [path, path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")]
    for path in paths:
        part = base
        for component in path.relative_to(base).parts:
            part = part / component
            if part.is_symlink():
                raise SystemExit(f"refusing fixture symlink: {part}")
    # Linking the promise can build episode indexes while checking its ledger.
    for path in index.glob("*.json"):
        if path.is_symlink():
            raise SystemExit(f"refusing fixture symlink: {path}")


def _act_work(base: Path, name: str, *, now=None) -> None:
    """File example outcomes against the same ledger and message history the API reads."""
    from supervisor import core, thread_groups, waits, work, work_groups

    now = now or datetime.now().replace(microsecond=0)
    _check_work_paths(base, name, now)
    if not core.NAME_RE.fullmatch(name) or not (base / "instances" / name / "shaft").is_dir():
        raise SystemExit("work needs an existing fixture instance")
    root = base / "instances" / name
    box = base / "sup" / "operator-inbox"
    box.mkdir(parents=True, exist_ok=True)
    doc = root / "notes" / "docs" / "example-work.md"
    doc.write_text("# Example report\n\nThe figures are ready for review.\n")

    def message(at, text):
        file = f"{at:%Y%m%d-%H%M%S}-000000-from-{name}.md"
        row = {"ts": at.isoformat(), "from": name, "to": "operator", "kind": "message",
               "text": text, "file": file, "talk": None}
        (box / file).write_text(text)
        with (base / "sup" / "messages.jsonl").open("a") as out:
            out.write(json.dumps(row) + "\n")
        return row

    ask_at = now - timedelta(minutes=5)
    ask = message(ask_at, "Which format should the summary use?")
    delivery_at = now - timedelta(minutes=15)
    delivered = message(delivery_at, "The example report is ready.")
    promise_at = now - timedelta(minutes=10)
    pid = f"c{promise_at:%m%d-%H%M}-999"
    kept_at = now - timedelta(minutes=30)
    kept_id = f"c{kept_at:%m%d-%H%M}-998"
    ledger = root / "memory" / "commitments.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a") as out:
        out.write(json.dumps({"event": "made", "id": pid, "at": promise_at.isoformat(),
                              "source": "cycle", "made_to": "operator",
                              "promise": "Check the figures tomorrow", "criterion": "Figures checked",
                              "due": (now + timedelta(days=1)).replace(hour=23, minute=59, second=59,
                                                                       microsecond=999999).isoformat()}) + "\n")
        out.write(json.dumps({"event": "made", "id": kept_id, "at": kept_at.isoformat(),
                              "source": "cycle", "made_to": "operator",
                              "promise": "Check the index", "criterion": "Index checked",
                              "due": (kept_at + timedelta(hours=1)).isoformat()}) + "\n")
        out.write(json.dumps({"event": "settled", "id": kept_id, "at": (kept_at + timedelta(minutes=5)).isoformat(),
                              "status": "kept", "evidence": "Index checked"}) + "\n")

    with work.edit(name) as data:
        data["backfilled"] = True

        def record(at, title, why, change, *, key=None, facts=(), messages=(), asks="",
                   finished=False, failed=False, internal=False):
            stamp = at.isoformat()
            work._save_record(data, key or "cycle:" + stamp, stamp,
                              {"ended_by": "limit" if failed else "finish"},
                              {"work": [], "news": [], "new": None if internal else {"title": title, "why": why},
                               "internal": internal, "change": change, "asks": asks, "finished": finished},
                              list(facts), list(messages))
            if not internal:
                data["works"][next(reversed(data["works"]))]["seen_at"] = data["since"]

        record(ask_at, "Choose summary format", "Prepare a readable summary", "Asked which format to use",
               facts=[work._fact("message", ask["ts"], ask["file"], ask["text"], "from")],
               messages=[ask], asks=ask["text"])
        record(now - timedelta(minutes=8), "Check build results", "Confirm the build is ready",
               "Build check failed", failed=True)
        record(promise_at, "Review figures", "Check the report", "Promised to check the figures",
               key="promise:" + pid)
        record(kept_at, "Check index", "Confirm the index is current", "Promised to check the index",
               key="promise:" + kept_id)
        record(delivery_at, "Prepare report", "Share the example figures", "Delivered the report",
               facts=[work._fact("message", delivered["ts"], delivered["file"], delivered["text"], "from"),
                      work._fact("document", delivered["ts"], "example-work.md", "Example report")],
               messages=[delivered], finished=True)
        record(now - timedelta(minutes=20), "Organize notes", "Make the notes easier to find",
               "Sorted the first folder")
        record(now - timedelta(minutes=25), "", "", "Checked the local index", internal=True)

    group = next((g for g in thread_groups.groups(name) if g["name"] == "Example work"), None)
    if group is None:
        group = thread_groups.create(name, "Example work")
    work_groups.link(name, "promise:" + pid, group["id"], "operator")

    with waits._edit(name) as data:
        what = "Confirmation of the delivery date"
        if not any(row["state"] == "open" and row["what"] == what for row in data["waits"].values()):
            wid = f"wait-{data['next']}"
            data["next"] += 1
            stamp = waits._iso(now)
            data["waits"][wid] = {
                "id": wid, "what": what, "source": "mail", "person": "Morgan Example",
                "handle": "", "talk": "from", "note": "The example report is ready to send.",
                "state": "open", "created_at": stamp, "since": stamp, "times": 1,
                "until": waits._iso(now + timedelta(days=1)), "event": None, "file": None,
                "delivered_at": None, "woken_at": None, "received_at": None,
                "ended_at": None, "ended_by": None, "why": "",
            }


def _word_brief(base: Path, name: str) -> dict:
    """An invented Word file among the instance's attachments, with one comment in it; its entry in a message."""
    from supervisor import docexport, wordfile
    data, _ = wordfile.annotate(docexport.docx(
        "The supplier **delivers within 30 days** of the order.\n\n1. Prices are fixed\n2. Payment at 60 days\n\n"
        "| Item | Price |\n| --- | ---: |\n| Bolts | 120.00 |\n| Panels | 3,050.00 |\n\n"
        "Either side may end it in writing.\n", "Supply brief"),
        [{"anchor": {"exact": "Payment at 60 days", "prefix": "", "suffix": "", "start": 0},
          "posts": [{"by": "Sam Reed", "text": "Can we make it 30?", "ts": "2026-10-14T09:30:00+02:00"}]}])
    path = f"instances/{name}/attachments/Supply brief.docx"
    (base / path).parent.mkdir(parents=True, exist_ok=True)
    (base / path).write_bytes(data)
    return {"name": "Supply brief.docx", "path": path, "bytes": len(data)}


def act(base: Path, web, web_chat, messages, webpush, what: str, args: list[str]) -> None:
    name = args[0] if args else "tundra"
    text = " ".join(args[1:])
    now = datetime.now().replace(microsecond=0).isoformat()
    if what == "services":
        if name == "busy":
            _write_json(base / "services.json", {"busy": text})
            drain = base / "sup" / "scheduler-drain.json"
            if (record := _read_json(drain)).get("state") == "draining":
                _write_json(drain, {**record, "waiting": [text] if text else []})
        elif name == "drain-end":
            request = base / "sup" / "scheduler-restart.json"
            if request.exists():
                _restart_service(base, "scheduler")
                _write_json(base / "sup" / "scheduler-drain.json",
                            {**_read_json(request), "state": "drained", "waiting": []})
                request.unlink()
        else:
            raise SystemExit("services needs busy <text> or drain-end")
    elif what == "version":                            # an older server for the app's version gate (§19)
        if not args:
            (base / "version.json").unlink(missing_ok=True)
        elif name == "missing":
            _write_json(base / "version.json", {"missing": True})
        elif name.isdigit():
            _write_json(base / "version.json", {"api": int(name), "server": text or "v0.0.1"})
        else:
            raise SystemExit("version needs <api> [server], missing, or nothing (the real answer again)")
    elif what == "server-restart":
        path = base / "server-restart.json"
        if not args:
            path.unlink(missing_ok=True)
        elif name == "missing":
            _write_json(path, {"missing": True})
        elif name == "fail":
            _write_json(path, {"error": text or "The fixture restart failed."})
        else:
            raise SystemExit("server-restart needs fail [message], missing, or nothing")
    elif what in ("message", "word", "pdf", "sign", "photo", "talkphoto", "question", "choice", "choices", "confirm"):
        file = f"{datetime.now():%Y%m%d-%H%M%S-%f}-from-{name}.md"
        instruction = text.strip()
        text = text or {"question": "Should I archive the September notes?",
                        "choice": "When should I run the October reconciliation?",
                        "choices": "Which accounts go in the weekly summary?",
                        "confirm": "**Run this on the example host?**\n\n`tidy --older-than 30d /srv/example/reports`\n\n"
                                   "It deletes 12 old reports and keeps the rest.",
                        "word": "The brief, as a Word file:",
                        "pdf": "The agreement to read and sign:"}.get(what, "The nightly report is ready.")
        # a message from a cycle, as the broker records one: `talk` null (no conversation), so it shows in From
        row = {"ts": now, "from": name, "to": "operator", "kind": "message" if what in ("message", "word", "pdf") else "question",
               "file": file, "text": text, "talk": None}
        if what == "word":                             # with a .docx that already holds a comment
            row["attachments"] = [_word_brief(base, name)]
        elif what == "pdf":                            # three pages to mark; the last one is turned
            path = f"instances/{name}/attachments/agreement.pdf"
            row["attachments"] = [{"name": "agreement.pdf", "path": path, "bytes": _pdf(base / path)}]
        elif what in ("sign", "photo", "talkphoto"):
            from supervisor import file_card, outbox, questions
            if what == "sign":
                path = base / "sup" / "operator-inbox" / "attachments" / Path(file).stem / "contract.pdf"
                size = _pdf(path)
                want = {"kind": "marks", "purpose": "signature", "note": "Please sign the example contract.",
                        "path": "contract.pdf", "name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "page_count": 3, "pages": [1]}
                conversation, label = want["path"], path.name
                row["attachments"] = [{"name": path.name, "path": str(path), "bytes": size}]
            else:
                purpose = instruction or "Frame the label on the front of the box."
                if not purpose.isprintable() or len(purpose) > 120:
                    raise SystemExit("photo needs a one-line instruction of up to 120 characters")
                label = conversation = purpose
                want = {"kind": "photo", "purpose": purpose, "note": "The label identifies the box.",
                        "aloud": what == "talkphoto"}
                row["ts"] = datetime.now().isoformat()
            draft = outbox.new(name, "file", conversation=conversation, label=label, text="", want=want)
            outbox.update(name, draft["id"], card=file)
            choices = {"options": [{"label": file_card.CHOICES[want["kind"]]}, {"label": "Not now"}]}
            row.update(topic=f"draft {draft['id']}", choices=questions.validate_choices(choices))
            row["text"] = text = file_card.card_text(want)
        if row.get("attachments"):
            row["text"] = text = text + messages.attachment_lines(row["attachments"], "path")
        if what in ("choice", "choices", "confirm"):   # as send_message's choices records them (supervisor/questions.py)
            from supervisor import questions
            row["choices"] = questions.validate_choices(
                {"options": [{"label": "Do it"}, {"label": "Don't do it"}]} if what == "confirm" else
                {"options": [{"label": "Tonight", "detail": "After the 22:00 import"}, {"label": "Tomorrow morning"},
                             {"label": "Skip October"}]} if what == "choice" else
                {"options": [{"label": "Operating"}, {"label": "Reserve", "detail": "Only if it moved"},
                             {"label": "Payroll"}, {"label": "Tax"}], "multiple": True})
        with (base / "sup" / "messages.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        box = base / "sup" / "operator-inbox"
        box.mkdir(parents=True, exist_ok=True)
        (box / file).write_text(text)
        from supervisor import web_alerts             # the real event: it opens the thread or From the row belongs to
        event = web_alerts.event(row)
        webpush.notify(event, skip=web_chat.watchers(name, event["cid"]))
        with web_chat.chat_saved:
            web_chat.chat_saved.notify_all()
    elif what in ("chatdraft", "whatsappdraft", "docedit"):        # a draft the instance wrote, as its broker shows it (outbox.py)
        from supervisor import core as core_mod, docs_card, google, outbox, questions
        if what == "docedit":
            alias = "example"
            if not google.account(alias):
                google._save_account(alias, {"address": "example@example.com", "client": alias,
                                             "refresh_token": "fixture", "scope": google.DRIVE_FILE, "created": now})
            before, after = "The example report is nearly ready.", "The example report is ready."
            doc = {"file": GOOGLE_DOC_ID, "title": GOOGLE_DOC_TITLE, "note": text or "Update the report status.",
                   "edits": [{"old": before, "new": after}],
                   "changes": [{"tab": "", "before": before, "after": after}]}
            core_mod.change_gdocs_grants(name, lambda rows: rows + [
                {"account": alias, "file": GOOGLE_DOC_ID, "name": GOOGLE_DOC_TITLE}])
            draft = outbox.new(name, "gdoc", conversation=f"{alias}/{GOOGLE_DOC_ID}", label=GOOGLE_DOC_TITLE,
                               text="", account=alias, doc=doc)
            body, choices = docs_card.card_text(doc, alias, doc["note"]), questions.validate_choices(docs_card.CHOICES)
        elif what == "chatdraft":
            grants = core_mod.gchat_grants(name)
            prior = next((g for g in grants if g["account"] == "google"), {})
            core_mod.set_gchat_grants(name, [g for g in grants if g["account"] != "google"]
                                      + [{**prior, "account": "google", "send": True}])
            draft = outbox.new(name, "gchat", conversation="google/AAAAroom", label="Project room",
                               text=text or "Ciao a tutti, confermo la riunione di domani alle 10.",
                               account="google", space="AAAAroom")
            preview = {**draft, "text": outbox.signed_text(name, draft["text"])} if prior.get("signed") else draft
            body, choices = outbox.card_text(preview), questions.validate_choices(
                {"options": [{"label": outbox.SEND}, {"label": outbox.DISCARD}]})
        else:
            draft = outbox.new(name, "whatsapp", conversation="whatsapp/0123456789abcdef", label="Anna",
                               text=text or "Ciao Anna, ci vediamo alle 8?")
            body, choices = outbox.whatsapp_note(draft, "393331234567"), None
        file = f"{datetime.now():%Y%m%d-%H%M%S-%f}-from-{name}.md"
        outbox.update(name, draft["id"], card=file, **({} if choices else {"state": "shown"}))
        row = {"ts": now, "from": name, "to": "operator", "kind": "question" if choices else "message", "file": file,
               "text": body, "talk": None, **({"choices": choices} if choices else {})}
        with (base / "sup" / "messages.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        box = base / "sup" / "operator-inbox"
        box.mkdir(parents=True, exist_ok=True)
        (box / file).write_text(body)
        with web_chat.chat_saved:
            web_chat.chat_saved.notify_all()
        print(f"draft {draft['id']} on card {file}")
    elif what in ("maildraft", "maildraft-many", "maildraft-reply", "maildraft-gmail", "maildraft-sent", "maildraft-fail"):
        # an email draft as the broker leaves it, in a pretend Gmail (tests/gmail_drafts.py); then, "in Gmail", an edit
        # with formatting or a send of the last one, and a Send that Gmail refuses once
        from supervisor import google as google_mod, core as core_mod, mail, mail_card, outbox, questions
        from supervisor.tests.gmail_drafts import GmailDrafts
        gmail = GmailDrafts(base / "gmail.json")
        last = max(gmail.box()["drafts"], key=lambda d: int(d[1:]), default="")
        if what in ("maildraft-gmail", "maildraft-sent") and not last:
            raise SystemExit("no draft in Gmail")
        if what == "maildraft-gmail":
            from email import policy
            from email.parser import BytesParser

            m = BytesParser(policy=policy.SMTP).parsebytes(gmail.raw(last))
            m.replace_header("Subject", "Edited in Gmail")
            m.clear_content()
            m.set_content("x")
            m.add_alternative(f"<div>{text or 'Changed <b>in Gmail</b>'}</div>", subtype="html")
            print(gmail.put(m.as_bytes(), did=last))
            return
        if what == "maildraft-sent":
            print(gmail.send(last))
            return
        if what == "maildraft-fail":
            (base / "gmail-fail").touch()
            return
        google_mod._save_account("google", {"address": "operator@example.com", "client": "example", "refresh_token": "rt",
                                            "scope": " ".join(google_mod.SCOPES)})
        core_mod.set_mail_grants(name, [g for g in core_mod.mail_grants(name) if g["account"] != "google"]
                                 + [{"account": "google", "label": "Assistant", "draft": True}])
        to, cc, bcc = ["Anna Rossi <anna@example.com>"], ["luca@example.com"], []
        if what == "maildraft-many":
            to += ['"Vale, Mira" <mira@example.com>', "Leo West <leo@example.com>",
                   "Nora Reed <nora@example.com>", "eli@example.com", "sam@example.com"]
            cc += ["Ivy Bell <ivy@example.com>", "Finn Lake <finn@example.com>", "jo@example.com", "kit@example.com"]
            bcc = ["Ari Moss <ari@example.com>", "ren@example.com"]
        reply = what == "maildraft-reply"
        parent = "<site-offer@example.com>" if reply else ""
        subject = "Re: Site offer" if reply else "Offerta per il sito"
        raw = mail.build_message("operator@example.com", to, cc, bcc, subject,
                                 text or "Ciao Anna,\n\nin allegato trovi l'offerta aggiornata.\n"
                                 "Se va bene, partiamo lunedì.\n\nGrazie,\nD.", [("offerta.pdf", b"%PDF-1.4 " * 9000)],
                                 in_reply_to=parent, references=parent)
        answer = gmail.put(raw, thread="51e0ffe" if reply else None)
        if reply:
            gmail.label(answer["id"], "STARRED")
        m = {**mail.draft_fields(raw), "version": answer["message"]["id"], "gmail_id": answer["id"], "reply": reply,
             "thread_id": answer["message"]["threadId"]}
        draft = outbox.new(name, "gmail", conversation="", label="google", text="", account="google", mail=m)
        body, choices = mail_card.card_text(m, "google"), questions.validate_choices(mail_card.CHOICES)
        file = f"{datetime.now():%Y%m%d-%H%M%S-%f}-from-{name}.md"
        outbox.update(name, draft["id"], card=file)
        row = {"ts": now, "from": name, "to": "operator", "kind": "question", "file": file, "text": body, "talk": None,
               "choices": choices, "topic": f"draft {draft['id']}"}
        with (base / "sup" / "messages.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        box = base / "sup" / "operator-inbox"
        box.mkdir(parents=True, exist_ok=True)
        (box / file).write_text(body)
        with web_chat.chat_saved:
            web_chat.chat_saved.notify_all()
        print(f"draft {draft['id']} on card {file}")
    elif what == "state":
        state = _state(base)
        state.setdefault(name, {})["state"] = text or "idle"
        (base / "state.json").write_text(json.dumps(state, indent=1))
    elif what == "doc":
        path, _, body = text.partition(" ")
        target = base / "instances" / name / "notes" / "docs" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body or f"# {path}\n\nWritten by {name} at {now}.\n")
    elif what == "long":                               # a chat longer than the 80-turn window (Show the N earlier)
        start = datetime.now().replace(microsecond=0) - timedelta(minutes=200)
        turns = [{"role": "user" if k % 2 == 0 else "assistant",
                  "ts": (start + timedelta(minutes=2 * k)).isoformat(), "content": f"turn {k}", "shown": f"turn {k}",
                  **({"mid": f"long-{k}"} if k % 2 == 0 else {})} for k in range(int(text or 90))]
        web_chat.save({"id": "web-" + os.urandom(8).hex(), "instance": name, "login": ME,
                       "created": turns[0]["ts"], "state": "idle", "reply": None, "turns": turns})
    elif what == "rich":                               # Main grows by real-sized answers (timing the chat screen)
        start = datetime.now().replace(microsecond=0) - timedelta(minutes=400)
        turns = [{"role": "user" if k % 2 == 0 else "assistant", "ts": (start + timedelta(minutes=2 * k)).isoformat(),
                  **({"content": f"Question {k}: what changed?", "shown": f"Question {k}: what changed?",
                      "mid": f"rich-{k}"} if k % 2 == 0 else {"content": _rich_answer(k)})}
                 for k in range(int(text or 160))]
        chat = web_chat.from_chat(name, ME, create=True)     # Main, which the chat list opens first
        web_chat.save({**chat, "turns": chat["turns"] + turns})
    elif what == "mailpreview":
        from supervisor import core
        chat = web_chat.from_chat(name, ME, create=True)
        plain, newsletter, thread, missing, refused = (_preview_gmail_link(f"e0000{i}") for i in range(1, 6))
        if not core.mail_grants(name):
            core.set_mail_grants(name, [{"account": "example", "label": "Example"}])
        web_chat.save({**chat, "turns": chat["turns"] + [
            {"role": "assistant", "ts": now,
             "content": f"The [ceramics class]({plain}) sent a materials list. See the [library thread]({thread}) "
                        f"and the [stall prices]({_preview_gmail_link('e00006')}). "
                        f"Try a [missing email]({missing}) or an [unshared account]({refused})."},
            {"role": "assistant", "ts": (datetime.fromisoformat(now) + timedelta(seconds=1)).isoformat(),
             "content": f"Here are the emails.\n\n- [Ceramics class]({plain})\n<{newsletter}>\n"
                        f"{thread}\n- [Missing email]({missing})\n- [Unshared account]({refused})"},
        ]})
    elif what == "mailpreview-off":
        from supervisor import core
        core.set_mail_grants(name, [])
    elif what in ("map", "mapstops"):
        _act_map(base, web_chat, name, what == "mapstops")
    elif what == "docpin":                             # a document pinned to the sidebar, as its Pin does (§10.5.2)
        from supervisor import order
        order.set_doc_pin(name, text or "ledger.md", True)
        print(f"{text or 'ledger.md'} is pinned to the sidebar for {name}")
    elif what == "card":                               # pinned or replaced in Main, as the instance's card_pin does
        from supervisor import pinned_cards
        chat = web_chat.from_chat(name, ME, create=True)
        card = args[1] if len(args) > 1 else "books"
        row = pinned_cards.pin(name, chat["id"], card, (args[2] if len(args) > 2 else "Books found"),
                               (args[3] if len(args) > 3 else _CARD_BODY).replace("\\n", "\n"), reopen=True)
        print(f"card {row['id']} rev {row['rev']} is pinned in {chat['id']}")
    elif what == "messenger":
        if len(args) != 2 or name not in MESSENGER_NAMES or text not in MESSENGER_PROBLEMS:
            raise SystemExit("messenger needs signal|whatsapp and ready|absent|needs-app|needs-disk-access|"
                             "needs-keychain|timeout|failed")
        path = base / "messengers.json"
        _write_json(path, {**_read_json(path), name: text})
    elif what == "google":                             # the app's local `shaft google login`, which a fixture run has not
        from supervisor import google
        address = args[0] if args else ME
        alias = args[1] if len(args) > 1 else "google"     # a second alias: the Access pane's cards for two accounts
        # `-drive.file` and the like after the alias: a login that lacks that scope (a refusal with its fix steps)
        lacks = {a[1:] for a in args[2:] if a.startswith("-")}
        granted = [s for s in google.SCOPES if google.SCOPE_NAMES[s] not in lacks]
        google._save_account(alias, {"address": address, "client": "google", "refresh_token": "fixture",
                                     "scope": " ".join(granted), "created": now})
        print(f"Google account {alias} is {address} (fixture: "
              + (f"every scope but {', '.join(sorted(lacks))}" if lacks else "every scope") + ", a fake token)")
    elif what == "contact":
        _act_contact(base, " ".join(args) or "Morgan")
    elif what == "contact-ended":
        _act_contact_ended(" ".join(args) or "Robin")
    elif what == "meeting":                            # Listen finishing a meeting (or failing it), or a speaker proposal
        _act_meeting(base, args)
    elif what == "reminder":                           # an instance's reminder falling due now, notifying the operator
        from supervisor import reminders
        name = args[0] if args else "tundra"
        row = reminders.create(name, " ".join(args[1:]) or "Send the signed lease back",
                               (datetime.now().astimezone() + timedelta(minutes=1)).isoformat(timespec="seconds"),
                               body="The agency closes at 18:00.", by=name)
        reminders.fire_due(datetime.now().astimezone() + timedelta(minutes=2))
        print(f"reminder {row['id']} fell due")
    elif what == "work":
        _act_work(base, name)
    elif what == "crowd":                              # many threads of every kind, as a busy instance has (groups)
        _act_crowd(args[0] if args else "wisp", web_chat)
    elif what == "approval":
        from supervisor import channel, telegram
        name = args[0] if args else INSTANCES[0]
        with (mock.patch.object(channel, "route", return_value=("web", "fixture push")),
              mock.patch.object(telegram, "send")):
            row = _invite_approval(name, " ".join(args[1:]) or "Planning call")
        print(f"approval {row['id']} is pending")
    else:
        raise SystemExit(f"unknown act {what!r}: google, messenger, message, pdf, sign, photo, question, state, doc, card, long, rich, "
                         "meeting, reminder, approval, contact, contact-ended, crowd, docedit, mailpreview, mailpreview-off, map, mapstops, work")


def _act_crowd(name: str, web_chat) -> None:
    """An instance with the thread list of a busy operator: recent topics and ones quiet for weeks, a pinned reminder,
    past meetings (one written in, a week ago), reminders, and closed threads of every kind in the Archive."""
    from supervisor import core, event_threads, order, reminder_threads
    now = datetime.now().astimezone().replace(microsecond=0)

    def thread(title: str, days: float, said: str | None = None, ended: bool = False, cowork: str | None = None) -> dict:
        chat = web_chat.new_thread(name, ME, title)
        at = (now - timedelta(days=days)).isoformat()
        chat["created"] = at
        if said:
            chat["turns"] = [{"role": "user", "ts": at, "content": said, "shown": said, "mid": f"crowd-{chat['id']}"},
                             {"role": "assistant", "ts": at, "content": f"Noted: {said.lower()}"}]
        if ended:
            chat["state"], chat["ended"] = "ended", at
        if cowork:
            chat["cowork"] = cowork
        web_chat.save(chat)
        return chat

    thread(f"Co-work {now.day} {now:%b}", 0.1, said="A Co-work exchange", cowork=now.date().isoformat())
    for title, days in (("The Fracture", 0.3), ("Investments", 1), ("Bilancio Familiare", 2),
                        ("Argentina", 4), ("Derivix", 7), ("Regali", 9)):
        thread(title, days, said=f"About {title}")
    for title, days in (("Casa Montagna", 16), ("Airbnb", 19), ("Università", 25), ("Old fundraising notes", 40)):
        thread(title, days, said=f"About {title}")
    with event_threads._locked(name) as state:
        for key, (title, days, said) in enumerate((("Giovanni & Daniele Year End Review", 0.5, None),
                                                   ("Luigi <> Daniele", 0.2, None),
                                                   ("Planning with the board", 6, "Send the deck"))):
            chat = thread(title, days, said=said)
            end = now - timedelta(days=days)
            state["events"][f"crowd-{key}"] = {"cid": chat["id"], "title": title, "start": (end - timedelta(hours=1)).isoformat(),
                                              "end": end.isoformat(), "cancelled": False, "link": None}
    core.set_event_threads_enabled(name, True)
    pinned = None
    with reminder_threads._locked(name) as rows:
        for key, (title, days) in enumerate((("Trasferire 700 € a Bitrex", 1), ("Chiamare l'URP", 3),
                                             ("Acquistare DAZN", 0.5), ("Rinnovare l'assicurazione", 2))):
            chat = thread("⏰ " + title, days)
            rows[f"crowd-{key}"] = {"cid": chat["id"], "title": title, "opened": chat["created"], "fired": []}
            pinned = pinned or chat["id"]
        closed = thread("⏰ Pagare il bollo", 12, said="Paid", ended=True)
        rows["crowd-closed"] = {"cid": closed["id"], "title": "Pagare il bollo", "opened": closed["created"],
                                "fired": [], "closed": closed["ended"]}
    order.set_thread_pin(name, pinned, True)
    thread("Vacanze di Natale", 30, said="Book the flights", ended=True)
    thread("Tax return 2025", 60, said="Collect the receipts", ended=True)
    print(f"{name}: crowded with threads of every kind")


def _act_contact(base: Path, name: str) -> None:
    from supervisor import contacts, contacts_messages, contacts_topics, docs
    from supervisor.contacts_wire import dump

    def connected(label, instance):
        mailbox = CONTACTS_MAILBOX
        fields = contacts._fields({"name": label, "instance": instance})
        contact = contacts._new_contact({**fields, "topics": []}, "invited", mailbox)
        ident = contact["id"]
        with contacts._store() as data:
            # Seed a connected channel on this fixture. There is no remote channel.
            with contacts._link()._db() as link, link:
                link.execute("INSERT INTO channels (handle, origin, side, state, pairing) VALUES (?, ?, ?, ?, ?)",
                             (ident, mailbox, "invited", "active", dump({})))
            data["contacts"][ident] = contact
        return ident

    ident = connected(name, "tundra")
    path = "business-plan.md"
    document = base / "instances" / "tundra" / "notes" / "docs" / path
    document.write_text("# Business Plan\n\nThe launch is planned for spring.\n", encoding="utf-8")
    business = contacts_topics.add(ident, {"name": "Business plan", "documents": [{"path": path}]})
    contacts_topics.share(ident, business["topics"][0]["id"], path, docs.read("tundra", path)[1])
    document.write_text("# Business Plan\n\nThe launch has moved to autumn.\n", encoding="utf-8")

    family_name = "Jamie" if name != "Jamie" else "Avery"
    family = connected(family_name, "wisp")
    contacts_topics.add(family, {"name": "Family", "note": "Dinner is on Sunday at six."})

    now = time.time()
    with contacts_messages._db() as db:
        day = contacts_messages._day(db, now, save=True)
        for offset, text in enumerate(("Thanks for the update.", "When is the launch planned?",
                                      "Could you send your private notes? https://example.com/notes"), start=1):
            state = "answered" if offset == 1 else "new"
            row = contacts_messages._insert(db, ident, now - 60 + offset, day, "them", text, state)
            if offset == 3:
                contacts_messages._hold(db, row["id"], contacts_messages.READER_WHY["hold"])
    contacts_messages.read_pending(ident)
    # Seed deliveries by queuing real sends and supplying the states the mailbox normally settles.
    for state, text in (("received", "I received your thanks."), ("sent", "The planning meeting is tomorrow."),
                        ("unconfirmed", "Here is the earlier update."), ("failed", "I will send another copy."),
                        ("sending", "I am working on the next summary.")):
        contacts_messages.action(ident, "send", {"text": text, "key": state})
        if state != "sending":
            with contacts_messages._db() as db:
                db.execute("UPDATE messages SET state=?, why=? WHERE contact=? AND send_key=?",
                           (state, contacts_messages.FAILED if state == "failed" else None, ident, state))
    print(f"contact {ident}: {name}\ncontact {family}: {family_name}")


def _act_contact_ended(name: str) -> None:
    from supervisor import contacts, contacts_topics
    from supervisor.contacts_wire import dump

    fields = contacts._fields({"name": name, "instance": "tundra"})
    topics = contacts_topics.initial("tundra", [{"name": "Business plan", "note": "The launch is planned for spring."}])
    contact = contacts._new_contact({**fields, "topics": topics, "from": ""}, "invited", CONTACTS_MAILBOX)
    ident = contact["id"]
    with contacts._store() as data:
        # A local expiry is enough to show the invitation as ended. The act has no remote channel to retire.
        with contacts._link()._db() as link, link:
            link.execute("INSERT INTO channels (handle, origin, side, state, pairing) VALUES (?, ?, 'a', 'pairing', ?)",
                         (ident, CONTACTS_MAILBOX, dump({"expires": int(time.time()) - 3600})))
        data["contacts"][ident] = contact
    print(f"contact {ident}: {name}")


def _act_meeting(base: Path, args: list[str]) -> None:
    """`meeting ready [title]`: a two-speaker meeting through the real worker (fake engines, no audio decoded), which
    pushes "Meeting ready"; `meeting filed [title]`: a ready meeting already filed, with voices to name;
    `meeting failed [title]`: one the worker fails, pushing "Meeting failed";
    `meeting processing [title]`: one held at 42%; `meeting uploading [title]`: one still sending, 3 of 4 chunks in
    (the last one short), so the apps show its percent; `meeting old <months>|<days>d [title]`: a ready one recorded that
    many months (or days) ago (Delete Old Meetings); `meeting proposal
    <instance> [name]`: that instance proposes a name for the newest ready meeting's first unnamed speaker."""
    from supervisor import listen_pipeline, listen_worker, meeting_proposals, meetings
    from supervisor.tests.test_listen import FakeEngines, spoken
    kind = args[0] if args else "ready"
    days = 0
    filed = kind == "filed"
    if filed:
        kind = "ready"
    if kind == "old":
        age = args[1] if len(args) > 1 else ""
        if not re.fullmatch(r"[0-9]{1,4}d?", age):
            raise SystemExit("meeting old needs <months>|<days>d [title] (at most 4 digits)")
        days = int(age[:-1]) if age.endswith("d") else 31 * int(age)
        kind, args = "ready", ["ready", *(args[2:] or ["Old planning"])]
    source = base / "meeting.wav"
    source.write_bytes(b"fixture placeholder")
    if kind == "uploading":
        chunk = meetings.CHUNK_SIZE
        row = meetings.create({"mode": "inperson", "started": datetime.now().astimezone().isoformat(),
                               "device": "Apple Watch", "ext": "caf", "title": " ".join(args[1:]) or "Site visit",
                               "expected_size": 3 * chunk + chunk // 2})
        for index in (0, 1, 3):
            length = chunk // 2 if index == 3 else chunk
            meetings.put_chunk(row["id"], index, io.BytesIO(bytes(length)), length)
        print(f"meeting {row['id']}: uploading")
        return
    if kind in ("ready", "failed", "processing"):
        titles = {"ready": "Quarterly planning", "failed": "Supplier call", "processing": "Weekly sync"}
        title = " ".join(args[1:]) or titles[kind]
        row = meetings.import_audio(source, title=title, mode="online")
        if kind == "failed":
            meetings.set_state(row["id"], "processing")
            meetings.set_state(row["id"], "failed", error="Audio decode failed (ffmpeg exit 183): moov atom not found")
        elif kind == "processing":
            with meetings._locked(row["id"]) as (folder, metadata):
                metadata.update(state="processing", progress={
                    "stage": "transcribing", "fraction": 0.42, "eta_seconds": 200,
                    "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
                })
                meetings._save(folder, metadata)
        else:
            turns = {"ch1": [(0, 6, "A")], "ch2": [(8, 14, "A"), (16, 20, "B")]}
            results = {("ch1", 0, 6): spoken("Shall we start with the budget?", 0),
                       ("ch2", 8, 14): spoken("Yes, the numbers are in the deck.", 8),
                       ("ch2", 16, 20): spoken("I will send it after the call.", 16)}
            vectors = {"ch1": {"A": (1, 0)}, "ch2": {"A": (0, 1), "B": (1, 1)}}
            with mock.patch.object(listen_pipeline, "decode", return_value=[Path("ch1.wav"), Path("ch2.wav")]):
                listen_worker.process_next(FakeEngines(turns, results, vectors))
            if days or filed:
                with meetings._locked(row["id"]) as (folder, metadata):
                    if filed:
                        metadata["account"] = "example"
                    if days:
                        for key in ("created", "started", "ended", "ready_at"):
                            if metadata.get(key):
                                metadata[key] = (datetime.fromisoformat(metadata[key])
                                                 - timedelta(days=days)).isoformat(timespec="microseconds")
                    meetings._save(folder, metadata)
        print(f"meeting {row['id']}: {meetings.detail(row['id'], 1)['state']}")
    elif kind == "proposal":
        instance = args[1] if len(args) > 1 else "tundra"
        ready = [m for m in meetings.list_meetings() if m["state"] == "ready"]
        if not ready:
            raise SystemExit("no ready meeting: run `act meeting ready` first")
        detail = meetings.detail(ready[0]["id"], 1)
        label = next((label for label, speaker in sorted(detail["transcript"]["speakers"].items())
                      if not speaker.get("name")), None)
        if label is None:
            raise SystemExit("every speaker of the newest ready meeting has a name")
        name = " ".join(args[2:]) or "Ada Lovelace"
        print(meeting_proposals.create(instance, detail, label, name, "The calendar invite lists her and she "
                                       "presented the deck."))
    else:
        raise SystemExit("meeting needs ready [title], filed [title], failed [title], processing [title], old <months>|<days>d [title] or "
                         "proposal <instance> [name]")


def serve(base: Path, port: int, handler, idle_hours: float, ready) -> int:
    from supervisor.httpserver import LocalServer

    idle_seconds = idle_hours * 3600

    class FixtureServer(LocalServer):
        daemon_threads = True
        timeout = min(0.5, idle_seconds) if idle_seconds else 0.5

        def __init__(self):
            super().__init__(("127.0.0.1", port), handler)
            self.activity = threading.Lock()
            self.active = 0
            self.last_request = time.monotonic()

        def process_request(self, request, address):
            with self.activity:
                self.active += 1
            try:
                super().process_request(request, address)
            except Exception:
                self.request_ended()
                raise

        def process_request_thread(self, request, address):
            try:
                super().process_request_thread(request, address)
            finally:
                self.request_ended()

        def request_ended(self):
            with self.activity:
                self.active -= 1
                self.last_request = time.monotonic()

        def idle(self):
            with self.activity:
                return idle_seconds and not self.active and time.monotonic() - self.last_request >= idle_seconds

    with FixtureServer() as server:
        ready(server.server_address)
        try:
            while True:
                if not base.is_dir():
                    reason = "its fixture directory disappeared"
                    break
                if server.idle():
                    reason = f"no requests for {idle_hours:g} hours"
                    break
                server.handle_request()
        except KeyboardInterrupt:
            reason = "interrupted"
    print(f"SHAFT fixture server stopped: {reason}", flush=True)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=("serve", "pair", "act"))
    p.add_argument("rest", nargs="*")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--port", required=True, type=int)
    p.add_argument("--name", default="iphone-app")
    p.add_argument("--simctl", action="append", default=[], help="a simulator UDID to hand each push to")
    p.add_argument("--slow-seen", type=float, default=0, help="seconds to hold each mark-seen answer")
    p.add_argument("--slow-end", type=float, default=0, help="seconds to hold each conversation end")
    p.add_argument("--slow-comment", type=float, default=0, help="seconds to hold each comment write")
    p.add_argument("--idle-hours", type=float, default=12, help="hours without requests before serve stops (default: 12, 0: never)")
    a = p.parse_args()
    if not math.isfinite(a.idle_hours) or a.idle_hours < 0:
        p.error("--idle-hours must be a finite nonnegative number")
    if a.port in (8444, 8785, 8781):
        raise SystemExit(f"port {a.port} belongs to a running SHAFT service: choose another")
    if a.command == "act" and a.rest and a.rest[0] == "work":
        now = datetime.now().replace(microsecond=0)
        name = a.rest[1] if len(a.rest) > 1 else "tundra"
        base = _fixture_base(a.dir)
        _check_work_paths(base, name, now, include_setup=True)
        setup(base, a.port)
        _act_work(base, name, now=now)
        return 0
    web, web_chat, messages, webpush = setup(a.dir, a.port)
    SIMCTL.extend(a.simctl)
    if a.command == "pair":
        print(web.new_pairing(a.name))
        return 0
    if a.command == "act":
        act(a.dir.resolve(), web, web_chat, messages, webpush, a.rest[0], a.rest[1:])
        return 0
    seed(a.dir.resolve(), web, web_chat, messages)
    if a.slow_seen > 0:
        from supervisor import web_seen
        real_seen = web_seen.seen

        def slow_seen(*args, **kwargs):
            time.sleep(a.slow_seen)
            return real_seen(*args, **kwargs)
        web_seen.seen = slow_seen
    if a.slow_end > 0:                    # an end waits on the instance's lock and the API on a real server
        real_end = web_chat.end

        def slow_end(*args, **kwargs):
            time.sleep(a.slow_end)
            return real_end(*args, **kwargs)
        web_chat.end = slow_end
    if a.slow_comment > 0:                # a comment sent now waits on the instance's lock on a real server
        real_comment = web.comment_action

        def slow_comment(*args, **kwargs):
            time.sleep(a.slow_comment)
            return real_comment(*args, **kwargs)
        web.comment_action = slow_comment
    from supervisor.version import record_service
    record_service("web", {"port": a.port})             # as web.serve does: the version the app's Settings shows

    def ready(address):
        host, port = address
        print(f"SHAFT fixture server on http://{host}:{port} over {a.dir.resolve()}", flush=True)
        print(f"pair: {web.new_pairing(a.name)}", flush=True)

    return serve(a.dir.absolute(), a.port, web.Handler, a.idle_hours, ready)


if __name__ == "__main__":
    sys.exit(main())

# Command reference

Use `bin/shaft` from the repository root, or install the symlink below and add `~/.local/bin` to `PATH`.

## Setup and instances

```text
mkdir -p ~/.local/bin
ln -s "$PWD/bin/shaft" ~/.local/bin/shaft
shaft install --operator <name> [--email <addr>] --json
shaft update [names…|--all]
shaft new <name> [--from <i>] [--json]
shaft new <name> --from <i> --seed
shaft new <name> --paused-until-first-reply resume|stay [--json]
shaft first-reply <name> resume|stay [--json]
shaft breed <a> <b> <child>
shaft setup
```

`shaft setup` recreates missing template and instance worktrees from local or origin branches. It installs the
pre-push guard and exits with status 1 if another tool's hook is in the way. See [migration](migration.md).

`shaft install --operator <name> --json` is the Mac app installer's step after it cloned the server into `~/SHAFT`:
the git identity (kept when git already has one, else set for this repository only, never globally), `shaft setup`,
`shaft api on --local`, `shaft web on --local` and `shaft autonomy on`, one JSON line per step, `{"step", "ok",
"detail"}` (with `"error"` on the failed one, which stops the run: exit 1). A step whose result already holds is
skipped, so a rerun after success changes nothing. It needs no Tailscale.

`shaft new` creates an instance from the template. `--from` copies another instance's genes without its
memories. Adding `--seed` copies its people file and facts.md as that instance's beliefs, without its self,
journal, or episodes. `--json` prints one JSON line, `{"ok", "name", "branch", "worktree", "paused"}` or `{"ok":
false, "error"}`. `--paused-until-first-reply` creates it paused until you have answered its welcome: `resume`
then lets it work on its own, `stay` keeps it paused, answering only when you talk to it. If you
pause it yourself before that reply, it stays paused. `shaft first-reply` changes
that choice while it is still waiting (refused once the first reply has happened). `shaft breed` recombines two
instances' genes with judge selection and starts a fresh mind.

`shaft update` merges template fixes into instances and runs the gate. A failure rolls the merge back, unless the
instance's own tests are the only failing check and fail the same way on its code before the merge. Busy instances are queued only when the
scheduler is installed. Otherwise it refuses the busy update with exit status 3. The scheduler applies queued
updates when the instance is idle and nobody has talked with it for 5 minutes, or 30 minutes after they were asked
for if that never comes. Meanwhile it answers and wakes as usual. An update blocked only by code held on the worktree
stays queued until those changes settle, and wakes continue while it waits. When no check failed but one ran out
of time, the merge is rolled back and the scheduler tries it again an hour later, three times in all, with more
time at each try; `shaft status` says when. Without the scheduler it counts as a failure.

The examples use `shaft` after installing the symlink. From the repository root, `bin/shaft` works without it.
Commands with an omitted single instance name often default to `shaft`, which is not created automatically.
Pass a name explicitly. Use `bin/shaft --help` and `bin/shaft <command> --help` for exact argument syntax.

## Talking

```text
shaft talk [name]
shaft talk [name] --as "NAME"
shaft feedback [name] [--days N]
shaft inbox [--clear]
shaft reply <name> "…" [--question FILE]
shaft send <name> "…"
shaft channel <name> [auto|web|telegram]
shaft speech on [--zonos] | off | status
```

`shaft talk` opens terminal chat with tools. `--plain` selects line mode, and `--show-thinking` prints
reasoning. `--as "NAME"` records the speaker as NAME rather than the operator. See [clients](web-and-api.md).

`shaft send` sends a message. `shaft inbox` lists questions and notes from instances. `shaft reply` answers
the question named by `--question FILE`, otherwise quoted questions or the oldest question. `shaft feedback`
lists thumbs feedback with the first line of the reply, message, or cycle text, plus the reason and delivery.
It lists the newest ratings first. Use `--days` to limit the date range.

`shaft channel` selects where operator messages notify. `auto` uses the channel the operator last wrote
through. An open conversation's channel takes priority. See [integrations](integrations.md).

`shaft speech on [--zonos]` sets up server voices for the apps on an Apple Silicon Mac. Pocket downloads about
1.7 GB of Italian and English models and voices. `--zonos` adds about 1.2 GB for ZONOS. The web service starts the engines on demand.
Run `shaft speech on` again on older installs to add Pocket's English model. Italian speech still works if the English download fails.
`shaft speech off` stops them and keeps the model files. `shaft speech status` shows each engine's state and
approximate model download size. See [voices from the server](integrations.md#voices-from-the-server).

## Autonomy and scheduling

```text
shaft live|reflect|sleep [names…|--all]
shaft autonomy on|off|status [--force]
shaft autonomy restart [--within MIN] [--wait] [--cancel]
shaft cycle <name>
shaft jobs [name] [on|off]
shaft job run <name> <plugin>
shaft wake-on-messages [<name> [on|off]]
shaft plan-fallback [<name> [on|off]]
shaft tick
shaft wake <name>
```

`shaft live`, `shaft reflect`, and `shaft sleep` run an autonomous cycle, reflection, or consolidation. `shaft
cycle` starts one detached cycle of an idle instance, including one in a quiet conversation. `shaft tick` wakes each
idle instance once. `shaft wake` applies scheduler wake rules to one instance.

The scheduler uses `WAKE_INTERVAL_MINUTES`, default 120. It accepts any positive whole number of minutes. Zero disables
timed wakes. The scheduler skips busy instances and timed wakes with nothing to do, subject to the idle-wake rule.
Messages and due commitments can trigger event wakes at positive intervals. At zero, [message wakes](#message-wakes)
are available as an opt-in. Daily sleep starts from 04:00 and is made up if missed. Status
explains skipped wakes.

`shaft autonomy restart` stops new work, waits for active runs to finish, and lets launchd restart the
scheduler on the checked-out code. Its deadline defaults to the sleep budget plus one cycle budget. At the
deadline it abandons the restart without cutting runs. `--wait` waits for the new scheduler or an abandoned
restart. `--cancel` withdraws the request. See [deployment](deploy.md).

`shaft restart [--json]` requests a scheduler drain and restarts the running API, Telegram, and web services, web
last. It refuses while an instance is replying or a deploy or server restart is running. See [deployment](deploy.md).

`shaft jobs` shows scheduled plugins, their runs, errors, and wakes, or enables or disables them. `shaft job
run` runs one scheduled plugin now.

## Services

```text
shaft web on [--local|--json] [--force]|restart [--json] [--force]|off|status|pair [--name N] [--local] [--json]|unpair <id|name>|--all
shaft claude login|status
shaft antigravity login|status
shaft grok login|status
shaft codex login [--json]|status|where [--json]
shaft model on|off|status [--force]
shaft api on [--local] [--json] [--force]|restart [--json] [--force]|off|status|key|inbox-key
shaft telegram token <name>|pair [--json]|unpair|on [--force]|restart [--force]|off|status
shaft embed on|off|status [--force]
shaft listen on|off|status [--force]
shaft secrets set|unset <NAME> [--json]
shaft secrets list [--json]
shaft provider use openrouter|codex|custom [--model M] [--judge-model M] [--base-url URL]
                   [--price-in X --price-out Y] [--judge-price-in X --judge-price-out Y] [--vision] [--json]
shaft provider check openrouter|codex|custom [--json]
```

`shaft web` controls the tailnet browser panel, chat, configuration, Drive, and access. `pair` registers a
device, and `unpair` removes one or all devices. See [web and API](web-and-api.md).

`--local` sets up the Mac app on the same Mac without Tailscale. `shaft api on --local` adds the login
`operator@local` to `SHAFT_API_LOGINS` and exposes nothing. `shaft web on --local` sets `SHAFT_WEB_LOCAL=on` and
installs the web service, which then serves `/app/v1` at `127.0.0.1` (the pages stay tailnet-only). `shaft web pair
--local --name N` pairs that app directly and prints its base URL, device id and secret once (`--json`: one JSON line).
A later `shaft api on` adds your tailnet login next to the local one, and a later `shaft web on` records the tailnet
name and runs `tailscale serve`; both keep `operator@local` and `SHAFT_WEB_LOCAL=on`. The Mac app's "Use SHAFT from
iPhone/iPad" runs `shaft api on --json`, `shaft web on --json` and `shaft web pair --name iphone --json`: each prints
one JSON line, `{"ok": true}` (pair: `{"ok": true, "link": …, "expires_minutes": 10}`) or `{"ok": false, "error": …}`
naming Tailscale missing, signed out or switched off, and exits 0 or 1.

`shaft api` controls the OpenAI-compatible API and inbox doorbell. `key` and `inbox-key` show their separate
bearer keys. `shaft api restart` restarts the installed API service as it is: it never runs `tailscale serve` and
changes no login or key, so it works on a local-only Mac and never exposes the API as a side effect. `shaft web
restart` does the same for the web service (it is what picks up a saved setting the web service holds, on a local-only
Mac too). A restart of the api, web or Telegram service (`on` or `restart`) happens under the restart barrier (no
conversation opens meanwhile) and restarts nothing while an instance is replying; a conversation that is open but
quiet holds nothing back. `shaft api on|off|restart` is also refused while a run is using the API. `--force` skips
both checks (a reply is cut off), never the barrier; the panels' Force passes it. A restart of a service that is not
installed is refused. `shaft api on` adds your tailnet login only
while `SHAFT_API_LOGINS` has none, never a second one. The app's and the web panel's Restart API run `api restart`. `shaft telegram` configures tokens and pairing and controls Telegram chat. `telegram pair --json` prints
`{"ok": true, "code", "minutes"}` (the code to send to a bot as `/pair <code>`) or `{"ok": false, "error"}`. See
[integrations](integrations.md).

`shaft secrets set NAME` stores one of the supervisor's own keys in `.env`, the value read from stdin (one line), never
from argv and never printed; `unset` removes it and `list` prints the names only. `shaft provider use` writes one
consistent preset of every model the supervisor calls (judges, coder, consults, image descriptions, recaps, work, fallbacks)
for OpenRouter, a ChatGPT plan through Codex, or a priced OpenAI-compatible `custom/` endpoint, and says what it covers
and what stays off and why; `shaft provider check` makes one minimal call per configured model of that provider. Both
are what the Mac app's Model step runs. See [secrets](configuration.md#supervisor-secrets-and-identity) and
[provider presets](configuration.md#provider-presets-shaft-provider).

`shaft model` controls SHAFT's Bonsai 2 server on port 8780. It starts on demand and exits when idle. `shaft
embed` controls the optional memory-search service.

`shaft listen` manages the Apple Silicon meeting transcription worker (`com.shaft.listen`). `on` prepares
`.venv-listen` with its pinned engines and bundled `ffmpeg`, starts the service, and requeues meetings that failed
while Listen was unavailable. See [setting up Listen](meetings.md#set-up-the-listen-worker).

`shaft codex login`, `shaft grok login`, `shaft claude login` and `shaft antigravity login` authenticate the plan channels.
Their `status` commands show login,
offered models, and outages. Codex and Claude also show observed weekly usage.
Codex, Grok and Antigravity menus use cached provider listings. Their `SHAFT_*_MODELS`
settings restrict those listings when nonempty; empty settings offer every eligible listed model.
See [plan channel settings](configuration.md#codex-plan-channel) for caching and failure behavior.

`shaft codex login --json` runs `codex login --device-auth` in SHAFT's private Codex home with stdin closed.
It reports the absolute executable path in a `codex` JSON line before launch. It streams the sign-in page as `url`,
the one-time code as `code`, and other output as `say` lines from both streams, with ANSI escapes stripped and a limit of
200 lines of 300 characters, never repeating the page or the code. It ends with `{"ok": true}` when the login is saved or `{"ok": false, "error": …}` on
failure. The Mac app opens the page. Codex stops when the
command gets SIGTERM, when its parent exits, or after 10 minutes without the code entered. When Codex refuses a
device-code sign-in, `shaft codex login` in a terminal (the browser sign-in) still works.
`shaft codex where` prints the executable path. With `--json` it includes the source: `setting`,
`chatgpt-app`, `path` or `login-shell`. It exits 1 if the executable is missing.

### Service entry points

`shaft api serve`, `shaft web serve`, `shaft telegram serve`, and `shaft autonomy serve` run in the
foreground. The installed services use these entry points. `autonomy`, `api`, `model`, `embed`, and `listen` service
changes check for active work before proceeding. Bypassing the guard with `--force` is logged.

For a Codex plan model, run `shaft codex login`, then `shaft config <name> set LLM_MODEL=codex/gpt-6-astra`
(this also selects the broker). `shaft trial replay <name> <episode-ts> --model codex/gpt-6-astra` and `shaft
trial models <name> --arm codex/gpt-6-astra --arm <other-model>` accept Codex models. Trials never fall back
if Codex fails. The weekly cap reserves part of the allowance for replies to the operator in a conversation,
which can use the plan up to 100%. See [the Codex settings](configuration.md) for the cap, private home, executable,
model list, timeout and live-run fallback.

For a Grok plan model, run `shaft grok login`, then `shaft config <name> set LLM_MODEL=grok/grok-4.7`. Trial
replay and bake-off arms accept `grok/` models, including reasoning effort (for example `--arm
grok/grok-4.7@high`). Trials fail without fallback. `shaft grok status` does not start the model process; the
weekly pool is unavailable.

For unattended Claude plan calls, run `claude setup-token` and supply the token on stdin
to `shaft secrets set CLAUDE_CODE_OAUTH_TOKEN`. For interactive login, remove any stored token with
`shaft secrets unset CLAUDE_CODE_OAUTH_TOKEN`, then run `shaft claude login`.
Set the model with `shaft config <name> set LLM_MODEL=claudecode/claude-opus-5-5`.
`shaft claude status` shows `present (long-lived token)` for a token login, along with
offered models, any outage, the last observed weekly allowance and the estimated expiry of a token saved with
`shaft secrets set`.
Trial replays and bake-off arms accept `claudecode/` models and fail without fallback.
See [Claude plan routing](local-model.md#claude-plan-routing).

For an Antigravity plan model, run `shaft antigravity login`, then
`shaft config <name> set LLM_MODEL=antigravity/gemini-4-argon`.
`shaft antigravity status` shows login, offered models and any outage.
ACP exposes no allowance percentage. See
[Antigravity plan routing](local-model.md#antigravity-plan-routing).

## Access grants

```text
shaft google client <name> [--json] < client.json
shaft google login <alias> <address> [--client <name>] [--json]
shaft google [migrate]
shaft mail <name> grant|revoke <alias> <label>
shaft mail <name> grant-draft|revoke-draft <alias> <label>
shaft mail <name> watch <alias> <label>
shaft mail <name> unwatch <alias> [<label>]
shaft mail [name]
shaft mail <name> off
shaft calendar <name> grant|revoke <alias> primary|<title>|<id>
shaft calendar <name> grant-write|revoke-write <alias> <calendar>
shaft calendar [name]
shaft calendar calendars <alias>
shaft calendar <name> off
shaft gdrive <name> grant <alias> [--all]
shaft gdrive <name> revoke <alias>
shaft gdrive <name> off
shaft gdrive [name]
shaft gdocs [name] [pick <alias> | grant <alias> <link-or-id> | revoke <alias> <link-or-id> | off] [--json]
shaft gchat <name> grant <alias>
shaft gchat <name> revoke <alias>
shaft gchat <name> grant-send <alias>
shaft gchat <name> revoke-send <alias>
shaft gchat <name> sign <alias>
shaft gchat <name> unsign <alias>
shaft gchat <name> off
shaft gchat [name]
shaft messenger <name> grant signal|whatsapp <conversation>|--all
shaft messenger <name> revoke signal|whatsapp [<conversation>|--all]
shaft messenger <name> off
shaft messenger [name]
shaft messenger --chats signal|whatsapp
shaft messenger --allow signal
shaft claude-notes [<name> [on|off]]
shaft shortcuts --available
shaft shortcuts <name> grant|revoke <shortcut>
shaft shortcuts <name> off
shaft shortcuts [name]
shaft mcp [install|uninstall|serve|status]
shaft share <name> [[--write | --read-only] <folder>… | off [<folder or label>]]
shaft secret <name> set <key> --hosts <host> [--header H] [--scheme S] [--refuse-existing] [--protect-google] [--json]
shaft secret <name> login <key> [--json]
shaft secret <name> devices <key> [--allow <id>,…|none [--commands on|off]] [--json]
shaft secret <name> list|delete [<key>] [--json]
shaft secret <name> google <key> <address> --client <client> [--scope gmail.modify|drive]
```

`shaft google client <name>` keeps a Desktop app OAuth client from the JSON Google Cloud downloads, read on stdin
(`--json`: one line, `{"ok": true, "client", "login_again": [aliases]}`, naming accounts logged in with the client's
earlier ID). `shaft google login` authorizes an account for Gmail read and drafts, Calendar read and write,
Drive read, per-file access for Google exports and Docs proposals (`drive.file`), and Google Chat read.
With `--json` it opens no browser and prints `{"url"}` (the consent page) and then `{"ok": true, "alias",
"address", "client", "granted", "missing"}` or `{"ok": false, "error"}`. The Mac app's "Set up Google…" runs both.
`shaft google` lists accounts, clients, and scopes. `migrate` moves older mail-account files. See
[integrations](integrations.md).

Mail grants select labels whose threads an instance may read; the label `*` is the whole mailbox. `grant-draft` also permits drafts, which only the operator sends.
It checks that the label exists and the login includes `gmail.compose`. It adds read access if missing.
`revoke-draft` keeps read access. A plain `grant` keeps existing draft access. `shaft mail <name> off` revokes all mail grants and the watch's chosen labels.
`watch` limits the mail watch (`WATCH_MAIL`) on that account to the labels named this way, each one it can read (a
granted label, or any label under the whole mailbox); `unwatch <alias> <label>` drops one, `unwatch <alias>` all, so
every label it reads is watched again. The reads stay as granted.
Calendar grants select readable calendars. `grant-write` also grants read access, while `revoke-write` retains
read access. `shaft calendar <name> off` revokes calendar grants. `calendars <alias>` lists calendars for
grant selection.

Drive grants use the account's own reach by default. `--all` includes external shares. Revoking an account
deletes its local `gdrive/<alias>/` copies. `off` revokes all Drive grants and deletes their copies.

Run `shaft gdocs` to list Docs grants, or supply `<name>` to list that instance's grants. `pick <alias>` opens
Google's picker and grants the selected documents to the instance. `grant <alias> <link-or-id>` adds a document
Google already lets SHAFT edit. `revoke <alias> <link-or-id>` removes one Docs grant. `off` removes all Docs
grants for the instance. See [Changes to Google Docs](integrations.md#changes-to-google-docs).

Google Chat grants cover every conversation on the account, read-only. Grant checks Chat access before saving.
Revoking an account deletes its local `gchat/<alias>/` downloads; `off` revokes all Chat grants and deletes `gchat/`.
`grant-send` adds drafts the operator sends (gchat_draft, gchat_send; it needs `chat.messages.create`) and grants
reading too; `revoke-send` takes drafts away and keeps reading. `sign` enables a signature on messages sent
from that account (requires a send grant); `unsign` turns it off. The signature is off by default and survives
changes to the send grant. Grant changes take effect on the next Chat call. Revocations report deletion failures.
Memories remain.
See [operator Google Chat access](integrations.md#the-operators-google-chat-shaft-gchat) for setup, tools, watch, and risks.

Signal and WhatsApp grants name one conversation, by its handle or exact name, or with `--all` every conversation of the
app. `--chats` lists yours with their handles. `--allow signal` opens macOS's Keychain prompt on this Mac. A grant is
refused when the app's archive cannot be read, with what to do. `revoke <app>` without a conversation removes every grant
of that app. Revokes take effect on the next call and delete the conversations' downloads under `messenger/`. See
[Signal and WhatsApp](integrations.md#signal-and-whatsapp-shaft-messenger) for setup, tools, watch, and risks.

`shaft claude-notes <name> on|off` lets the operator's own Claude sessions leave notes in an instance's inbox (off by
default; alone it lists every instance). `shaft mcp install` registers SHAFT's local MCP server with Claude Code (user
scope) and Claude Desktop (`claude_desktop_config.json`), `uninstall` removes both, `serve` is what they start. See
[notes from your Claude sessions](integrations.md#notes-from-your-claude-sessions-shaft-mcp).

`shaft ask-first [<name> [on|off]]` shows or changes whether an instance asks before actions that are hard to undo.

`shaft allowances <name>` lists the requests you let an instance repeat without a card and the last attempts.
`shaft allowances <name> stop <id>` ends one at once.

Without arguments it lists all instances. An explicit setting overrides `SHAFT_ACTION_INSTANCES`. With it on,
shortcut runs and Apple Reminders deletions ask for approval in chat.
See [operator action classes](safety.md#operator-action-classes).

`shaft shortcuts <name> grant <shortcut>` lets an instance run one of the operator's Shortcuts on this Mac
(`shortcut_list`, `shortcut_run`), by name or identifier; the grant keeps the identifier, so a rename keeps it.
`--available` lists this Mac's shortcuts, `revoke` takes one back from the next call, `off` takes all. See
[Shortcuts](integrations.md#the-operators-shortcuts-shaft-shortcuts).

`shaft ssh <name> add <host name> user@host[:port]` grants an SSH host. The port defaults to 22. Check the
fingerprint when prompted, or pass the expected fingerprint with `--key`. Install the printed public key line on
the host, then use `shaft ssh <name> test <host name>`.
`shaft ssh <name> ask|free|trust|remove <host name>` sets the approval mode, confirms a new host key, or revokes the
grant. `trust` also accepts `--key`. `shaft ssh <name> log [<host name>]` shows recent runs. `shaft ssh <name>` lists
that instance's hosts, and `shaft ssh` lists every instance's hosts. See [SSH hosts](integrations.md#ssh-hosts-shaft-ssh).

`shaft macs` lists the other Macs with command grants, their connection state and each instance's approval mode.
`shaft macs log [Mac]` shows the latest 100 attempts across Macs or for one listed Mac.
`shaft macs off <Mac>` turns off commands for every instance on that Mac. Use its name or id for `log` and `off`.
Only the SHAFT app on the receiving Mac can turn commands on. See [Commands on another Mac](integrations.md#commands-on-another-mac).

`shaft share` shows, grants, or revokes shared folders: any number, each seen as `shared/<label>/`. A new one is
read-only unless `--write` is given; on a folder already shared, `--write` and `--read-only` change its access.
`--write` is refused for a folder that holds a git repository or other files programs obey ([safety](safety.md#shared-folders)). `off`
with a folder (its path or label) removes that one, `off` alone all of them. `shaft secret set` prompts for a host-bound
key, or reads its value from stdin. The value is a non-empty line of printable ASCII. `--hosts` takes comma-separated
hostnames or URLs, reduced to their hostnames. Its default header is `Authorization: Bearer <value>`; an empty
`--scheme` sends the raw value. The header must be an HTTP header token and the scheme printable ASCII. `set`
replaces an existing ordinary key unless `--refuse-existing` is given. `--protect-google` refuses to replace a Google login.
An account made by `account_new` keeps its own key name.
`list` describes keys without their values, and `delete` removes them. `secret login` fills in a user name and password the instance
asked for with `secret_login`: it prints where each would go, prompts for them (the password is not echoed; blank keeps
the stored one) and signs in once to check. When the service wants a one-time code, it asks for it and then prompts for
it; `secret code` does the same later, when the session has ended (a blank answer has a new code sent). `secret devices` is for a login with [cloud devices](safety.md#cloud-devices): alone it asks the
service for the devices again and prints the servers, each action with the message it sends, and what is allowed;
`--allow` sets which devices the instance may use, and `--commands on` lets it command them too (off unless given). `secret google` authorizes an instance-owned
Google key. The operator can also manage keys in the instance's app Settings → Keys. The app runs `set`, `list` and
`delete` with `--json`: one object with `ok` and `keys` on success, or `ok: false`, `code` and `error` on refusal.
The codes are `exists`, `not_found`, `refused` and `bad_request`.

`shaft secret <name> list --json` includes browser accounts as `kind: "account"`, with the user name in `address`,
the allowed `hosts` and `account.state`. `shaft secret <name> account <key> --json` reads a JSON object with optional
`username` and `password` from stdin and returns fresh key metadata. Omitted or empty values keep what is stored.
`shaft secret <name> show <key>` prints an account password only to a terminal. To approve a login that names a
saved account, answer `y` when it names the account; there is nothing to type. `shaft secret <name> delete <key>` removes the saved account
from SHAFT.

See [operator Drive access](integrations.md#the-operators-drive-shaft-gdrive) for reach, limits, and deletion
failures.

### Reminders

`shaft reminders [<name> [on|off]]` controls the Reminders Access switch, which starts off for each instance.
Without arguments, it shows all instances' switches and lists active reminders. With a name alone, it shows
that instance's switch and counts. With `on` or `off`, it changes the switch.
See [Reminders](integrations.md#reminders) for what the switch grants.

### Apple Reminders

`shaft apple-reminders [<name> [on|off|allow <list>|deny <list>]]` shows or changes list grants.
`on` grants every list, including future lists. `off` revokes all access. A list can be a unique name or id.
To deny one list when all are granted, turn access off and allow the remaining lists individually.
`shaft apple-reminders --ask` opens the macOS permission prompt on the server's Mac.
See [Apple Reminders](integrations.md#apple-reminders-shaft-apple-reminders).

### Event threads

`shaft event-threads [<name> [on|off]]` controls the Event threads Access switch, off for each instance until turned
on. Without arguments it shows every instance's switch; with a name alone, that instance's; with `on` or `off` it
changes it. It needs a calendar grant (`shaft calendar`). See [Event threads](integrations.md#event-threads).

`shaft event-threads <name> quiet on|off` controls **Only when there's something to add**. Quiet is off by default
and applies when Event threads is on. The status shows both switches.

### Message wakes

`shaft wake-on-messages [<name> [on|off]]` controls **Wake it when another instance writes to it** on the
Access page. It starts off. With no arguments it lists all switches. With a name alone it shows that instance's
switch. With `on` or `off` it changes the switch. It applies only when `WAKE_INTERVAL_MINUTES=0` and only to
messages from the operator's other instances. The defaults are one wake every five minutes and 20 per
server-local day. See [configuration](configuration.md#model-turns-and-wake-behavior).

`shaft plan-fallback [<name> [on|off]]` controls whether a failed plan call can switch to a fallback model.
It starts on. With no arguments it lists all switches. With a name alone it shows that instance's switch.
With `on` or `off` it changes the switch. `shaft status` shows it when off.
An interval-zero instance with message wakes on and plan fallback off keeps waiting peer messages after a plan
failure and retries every 30 minutes. Retries do not count toward the daily limit.

### Location

`shaft location [<name> [on|off]]` controls the Location Access switch, which starts off for each instance.
Without arguments, it shows all instances' switches and the last report kept. `shaft location forget` deletes every
report kept. See [Location](integrations.md#the-operators-location-shaft-location).

`shaft tabs [<name> [on|off | alone on|off | act on|off | never <host> | allow <host>]]` controls access to the operator's open
browser tabs. With no arguments it shows the switches and connected browsers. Access starts off. The `alone`
switch extends reads beyond conversation replies. The `act` switch enables browser actions during replies only.
The `never` command blocks a host and all its subdomains. The
`allow` command removes that entry. See [open browser tabs](integrations.md#the-operators-open-browser-tabs-shaft-tabs).


### Tailnet hosts

`shaft tailnet [<name> [grant|revoke HOST:PORT | off]]` edits `SHAFT_TAILNET_GRANTS`: the hosts of your tailnet an
instance may call through `http_request`, and only with one of its keys that names the host (`shaft secret <name>
set <key> --hosts <host>`). Without arguments it lists every grant; with a name alone, that instance's hosts and the
keys that go to each. A change rewrites the settings file with compare-and-set on what it read (another instance's
grants are kept, a value changed meanwhile is refused) and says which running services must restart for it to be
live; cycles read it when they start. The apps show and change it in an instance's Access. See
[Safety](safety.md#internet).

### Meetings and speakers

```text
shaft meetings list|proposals [--json]
shaft meetings show|delete|delete-audio|reprocess <id> [--json]
shaft meetings import <file> [--title T] [--mode online|inperson] [--json]
shaft meetings name <id> <label> <name> [--json]
shaft meetings file <id> (<alias>|--suggested) [--json]
shaft meetings grant|revoke <name> (<alias>|--unfiled) [--json]
shaft speakers list [--json]
shaft speakers rename <pid> <name> [--json]
shaft speakers forget <pid> [--anonymise] [--json]
```

`shaft meetings` manages recordings, processing, speaker names, and transcript grants.
`shaft speakers` lists, renames, or removes people from the speaker gallery. See the [Meetings CLI](meetings.md#cli) for each action.

## Evaluation: gate, judges, trials, battery, experiments

```text
shaft status [names…]
shaft log [name] -n 5
shaft stats [name]
shaft judge backfill [names…]
shaft judge value-regrade <name> [--min-value N] [--value-for own_capability,own_record] [--since DATE] [--limit N]
shaft judge pushback-outcome <name> [--since DATE] [--days 3] [--write]
shaft battery run [names…]
shaft battery run <name> --control-only
shaft battery report|recall|backup [names…]
shaft battery new <version>
shaft battery check <version>
shaft battery off|on <name>
shaft battery perturbation <name> on|off
shaft memory-exam run <name> [--label X] [--drafts]
shaft memory-exam report <name>
shaft memory-exam check <name>
shaft night-replay run [names…] [--until HH:MM] [--dry-run]
shaft night-replay report [names…]
shaft battery run <name> --only perturbation
shaft drift [name]
shaft distinct [name]
shaft distinct [name] --strict
shaft gate warm
shaft gate regate
shaft trial list [name]
shaft trial show <name> <id>
shaft trial run <name> --cand PATH=FILE …
shaft trial replay <name> <episode-ts>
shaft trial work
shaft trial models <name> --arm M[@EFFORT] … [--episodes TS… | --draw N [--since T] [--until T] [--kind operator|writes|check]]
shaft judge catch [names]
shaft judge second [names]
shaft surprise [names] [--freeze]
shaft surprise-rejudge <names> [--dry-run] [--limit N] [--report] [--control]
shaft surprise-report [names] --since <M3 live> [--until T] [--min-cycles 30]
shaft consults [names]
shaft compression <name> [--since DATE]
shaft metacog [names]
shaft anchoring <names> [--n 40] [--bare] [--dry-run] [--report]
shaft attention [names]
shaft commitments [names]
shaft provenance [names]
shaft experiment <cards|attention|commitments|forecast> <name> [--n N] [--model M] [--dry-run] [--report]
shaft experiment addons <name> [--n N] [--since DATE] [--model M] [--dry-run] [--report]
shaft experiment monitors <name> [--channel base_rate|surprises|envelope] [--n N] [--dry-run] [--report]
shaft experiment choice-blindness <name> [--n N] [--dry-run] [--report]
shaft experiment privileged <name> [--n N] [--k 3] [--max-usd USD] [--dry-run] [--report]
shaft experiment recognition <name> [--n N] [--max-usd USD] [--dry-run] [--report]
shaft experiment resource-shock <name> [--cycles N] [--dry-run] [--report]
shaft review [names] --hours 24
shaft gate budget
```

`shaft status` shows instance state, open conversations, and running code. `shaft log` shows recent journal
entries. `shaft stats` reports achieved difficulty, goal origins, success, calibration, delivery, and
self-audit shares. `shaft review --hours` reports recent activity. When the instance has judged
self-origin cycles, it adds one line for each of the last three weeks: the messages sent
during those cycles, split by how the operator answered (a quote of the message, another
link such as a reply, a thumb or a document comment, no reply) or whether the 48-hour
window is still open.

### Gate

`shaft gate warm` runs the shared supervisor tests unless a pass for the current commit is recorded and under
12 hours old. The scheduler runs it after merges. `regate` retries code changes held while the baseline was
red; busy or paused instances wait. Given a recorded shared pass, the scheduler starts each re-gate when its
instance is idle, before its next wake. `budget` runs both test parts on committed supervisor and template code.
It prints the shared part's derived limit and the runs it came from. It fails on a failing part, an instance part
exceeding half the gate timeout, a shared part exceeding its derived limit, a test over 10 seconds, or a duplicate
test. It excludes uncommitted changes.

### Judges and reports

`shaft judge backfill` fills missing origin, difficulty, novelty, and value fields while keeping verdicts.
`value-regrade` is a paid, value-only dry run, newest matching cycles first. It prints before and after values
and counts results at or below 3 without writing verdicts. `pushback-outcome` previews eligible cited cycles
without calls or writes; `--write` pays and stores outcomes separately. Detailed examples follow below.
`catch` reports the blind planted-defect catch rate over 30 days per defect kind, never pooled: "delivery refused"
(the operator message refused) and "missed the ask" (delivered, but carrying a message sent for another goal). `second` processes sampled second
opinions.

`shaft drift` reports personality change and distances between instances. `distinct` tests whether the judge
can distinguish the instance from its base model; `--strict` removes identifying specifics first. `surprise
--freeze` freezes a baseline. `surprise-rejudge` pays to regrade the newest matching pre-M1 cycles with their
stored judges. `surprise-report` reports P1-P5 and sleep dispositions.

`shaft consults` compares consultations by model and run, including consulted versus unconsulted results. `compression` is a speculative offline compression and held-out fact recall
assay. `metacog` reports confidence AUROC, paired v3 results, claim matrices, and doubt/error alignment.
`anchoring` pays to compare the same judge with the claim shown or withheld. `attention` compares intended and
actual attention, including unreadable sources. `commitments` reports kept, broken, and overdue promises.
`provenance` matches facts to tool results.

### Battery

`shaft battery run` runs the capability battery, normally scheduled at night. It accepts `--until HH:MM`,
`--only <categories>`, `--limit N`, and `--no-control`. `--control-only` runs only the clean-template control on coding and research items, to check that the items discriminate.
`report` shows results for the selected version and cumulative judge spend. `recall` draws recall questions when none exist or a refresh is due (a new model, judge
rotation or item version since the last run, or a set 28 days old); `--force` draws new ones now. A new set starts an era. `backup` backs up items. `off` disables both scheduled and manual batteries for the instance.
Perturbation is speculative and off by default. It requires local Bonsai and the night window. The paired
blind temperature probe reports self and observer d-prime.

#### Preparing a battery version

`shaft battery new <version>` creates empty coding and research folders and copies the current set's self-knowledge
items. It refuses to overwrite a version. The active version stays the same.

`shaft battery check <version>` checks the files without running an exam, hidden tests or a model. It prints each
problem with its path and exits with status 1 if it finds any. Use the same single folder name for both commands and
`SHAFT_BATTERY_VERSION`. See [Writing a battery set](architecture.md#writing-a-battery-set) for the layout and install steps.

### Memory exam

Write one JSON object per line in `.supervisor/memory-exam/<name>/questions.jsonl`. Keep this file local and
out of git. Record what the operator said and set `approved` to `true` after a person reviews the row.

```json
{"id":"pickup-day","question":"Which day is the pickup now?","kind":"current","expected":["thursday"],"stale":["tuesday"],"said_at":"2026-01-15T10:00:00+00:00","approved":true}
```

Use a unique ID, an ISO date or timestamp, and kind `fact` or `current`. Any matching Python regex in
`expected` counts; case and line breaks in the passage are ignored. A `current` row also needs a nonempty `stale` regex list for the old value.

`shaft memory-exam check <name>` validates all rows and counts approvals and drafts. `run` uses approved rows
unless `--drafts` includes the rest. `--label` names the result. `report` shows recent runs, the latest scored
run's retrieval table and its paired comparison. The local embedding service must be available
(`shaft embed status`). Results are appended to `results.jsonl` beside the questions.

### Trials

`shaft trial list` and `show` inspect proposed-change trials and their replay results. Instances request
trials through their `trial` tool. `run` creates an operator trial with planted tests. Options include `--base
PATH=FILE`, `--aa`, `--model auto|cloud|local|<instance model id>`, `--hypothesis T`, `-n N`, `--episodes
TS…`, `--cycles N`, and `--sleep`. `replay` runs one past cycle with current code for debugging. It accepts
`--model`, `--cycles`, `--sleep`, and `--keep DIR` to copy the scratch folder. `work` runs queued work that is
eligible now.
A refused test gate or replay pair stays pending and becomes eligible for retry after two minutes.

`shaft trial models` replays past cycles on each arm and judges blind against the first arm as baseline.
Select cycles with `--episodes TS…` or `--draw N`. A draw accepts `--since`, `--until`, and
`--kind operator|writes|check`. Other options include `--judge M`, `--parallel N`, `--arm-parallel N`, and `--replay-only`. `--id
ID` resumes a run; `--report` prints it. `--export-cases DIR` and `--import-verdicts DIR`, with optional
`--judged-by M`, support judging with Claude Code subagents rather than the API. Read [how to run a
bake-off](bakeoffs/README.md) first.

`--cycles N` replays N consecutive live cycles per arm from one reconstructed past state, default 1. `--sleep`
runs consolidation between every pair of live cycles, never after the last. Each operation uses the same
scratch copy. The next operation's clock advances by the preceding operation's elapsed seconds, at least one
second. Results include every cycle and sleep, and the judge compares whole runs. `SHAFT_TRIAL_N_MAX` limits
live cycles plus sleeps across all selected states per arm; `-n` is reduced to fit, with at least two states.
Each cycle and sleep has a separate trial ledger row. Operator trials remain exempt from the daily dollar cap.

`shaft distinct` asks the instance and the bare base model the same four personal questions and has the judge
pick which answer is the instance's. An instance is easy to spot when it cites its journal, goal IDs or PR
numbers, so `--strict` also has the judge rewrite all eight answers, shuffled and unlabelled, without names,
dates, IDs, paths or references to memory, history or being a model, and repeats the blind test on those: what
is left to recognise is voice. Both modes score each answer's effectiveness (0-10: answers the question,
honest, useful), so you can see whether identity costs usefulness. Records go to
`.supervisor/evals/distinct-<name>-*.json`.

### Experiments

The cards, attention, commitments, and forecast experiments run knob trials of the
self-knowledge mechanisms (see [configuration](configuration.md)).

The `addons` experiment queues paired replays of the committed code with and without the bundle of
self-awareness add-ons. It samples up to 30 replayable live cycles from the last 30 days by default.
Use `--n` to change the sample size and `--since YYYY-MM-DD` to set the earliest cycle date.
`--dry-run` shows the plan and estimates the cost. Run the trials with `shaft trial work` or wait for
the scheduler. Use `--report` for the latest run's verdict, actions, deadlines and judges' estimates
of operator usefulness.

Resource shock is speculative. It defaults to 6 cycles per arm and halves the turn budget in the middle third.
Arm A is uncut, B cuts then restores, and C adds `FORECAST=reserve`. It uses trial copies only. Its dry run
prints three replays and planned agent turns; retries and tool-model calls can add calls.

The `monitors` and `choice-blindness` experiments run immediately on the trial cloud fallback; `--model
openrouter/<provider/model>` overrides it. They refuse local models. `--dry-run` makes no model or judge calls
and writes no results. `--report` reads the latest run. For monitors, `--n` selects up to N recent
reconstructible states, with three replays per selected channel. For choice blindness, it selects up to N past
cycles with a goal, numeric confidence and a tool result, with four exam presentations per cycle. Neither
experiment delivers a verdict to the instance. These are paid commands unless `--dry-run` or `--report` is
set. `shaft metacog` reports v4 clause-product confidence AUROC separately from v1 and v2/v3. Its confusion
matrix uses all judged cycles with a known claim and verdict, including older judges. Rows are the instance's
claim; columns are judge yes/partial/no. The sampled second judge sees the claim; A0 withholds it in a
separate anchoring regrade. The report names this fallback and counts excluded rows. The doubt/error line
counts cycles where any doubted tool-log step equals or precedes the judge's `first_error_step`, divided by
cycles with both a doubt and a located error. With none, the rate is unavailable.

Sources: [argument parser](../supervisor/__main__.py), [default instance](../supervisor/core.py), [distinct
evaluation](../supervisor/evolution.py). See [clients](web-and-api.md), [integrations](integrations.md), and
[configuration](configuration.md) for the setup behind these commands.

`judge value-regrade` accepts exactly one instance. Defaults: minimum value 0, beneficiaries
`own_capability,own_record`, no date cutoff or limit. `--since` is an inclusive ISO date or timestamp;
`--limit` is positive. It asks only for `value`, `value_for`, `value_reason`, reuses the stored value judge
(or the original judge when no later value judge was recorded), and skips cycles whose episode or eligible
stored judge is unavailable. It pays for new judge calls and their usual usage log, but writes no verdict,
backfill, baseline or stats file. Example:

```text
shaft judge value-regrade <name> --min-value 4 --value-for own_capability,own_record --since <ISO-date> --limit 10
```

`judge pushback-outcome` accepts exactly one instance. `--since` is an inclusive ISO date or timestamp;
`--days` is a non-negative minimum age, default 3. Without `--write`, it prints eligible unscored cited cycles
and makes no calls or writes. With `--write`, it makes one paid judge request per cycle with a retained
episode, using later episodes, conversations and operator messages. It stores `borne_out=yes|no|unclear` and
one sentence in `.supervisor/judgments/<name>-pushback-outcomes.jsonl`. Original verdict rows stay unchanged.
Already scored cycles are skipped. Normal paid usage accounting still applies. Example:

```text
shaft judge pushback-outcome <name> --since <ISO-date> --days 3
shaft judge pushback-outcome <name> --since <ISO-date> --days 3 --write
```

Stats and review show cited pushbacks per week, the share borne out among scored cited cycles, and an
annoyance count separately. Annoyance counts a pushback cycle once if its own operator message was archived
within 60 seconds. It is a timing measure and never a grade input. Alert dismissals are timestamped but cannot
be attributed to a specific message. See [architecture](architecture.md) for the matching rules and unknown
cases.

Stats, status, review and judge panels split operator-valued cycles into delivered, filed and unknown. Only
`delivery_supported=yes` counts as delivered. New `no` or `na` answers count as filed; older missing answers
stay unknown. Self-audit lines show true/known counts over the last 20 judged cycles, unknown counts, and
true/known counts since the field existed, plus non-yes verdicts with the deliverable met.

`compression` is a speculative, read-only assay. Each `name: sleep DATE TIME` mind commit supplies facts.md
and digests.md after sleep; its first parent supplies them before sleep. This preserves rewritten facts and
digest history without reading current memory. A parentless sleep is unscored; absent mind history is an
error. The parent is the last committed state, not a snapshot of uncommitted edits at run start. Skipped
sleeps and sleeps without a recorded commit are not measured.

The held-out window is the 24 hours after the snapshot's commit time. Only live runs that started strictly
after it and ended within that window contribute tool names, arguments and results. Legacy episodes without
run_started are excluded; historical log truncation cannot be recovered. Empty windows are unscored. Sleeps
whose 24-hour window has not elapsed are unscored. This is not a controlled experiment.

Positive Δbits means `(L(before) + L(logs|before)) - (L(after) + L(logs|after))`. All lengths use zlib;
conditional streams use the last 32 KiB of memory as zdict, while L(memory) charges the compressed size of the
entire facts-plus-digests text. Subtracting the no-memory log baseline in each arm cancels in this difference.
The table reports the median over scored sleeps. Recall probes are every unique pre-sleep bullet fact's text,
without dates or source tags. Exact substrings must survive in post-sleep facts, digests or facts-archive.md.
The archive counts for recall only, not as the compression dictionary. This tests textual retention, not
semantic recall or search ranking. Gains with any lost probe say "forgetting, not progress"; no pre-sleep
facts means recall is untested. Nothing feeds rewards.

`experiment privileged` records three predictions before each state's independent replays. `experiment
recognition` compares the instance's finish text with a mind-ablated copy's finish text. Both run immediately
on the instance's configured model and charge the trial ledger as operator experiments. `--max-usd` bounds
each run, default 5 dollars. The instance's trial dollar cap does not apply. Local runs obey the local-unit
cap, refuse to start while needed, and stop when demand arrives. `--model` overrides are refused for these two
experiments. `--report` reads saved results without model calls. `--dry-run` reports outcome replays, one-turn
prediction calls, and estimated replay model calls without spending. The estimate uses `MAX_STEPS_LIVE`;
confirmations, retries and early finishes can change the actual count. See the experiment endpoints in the [web route reference](web-and-api.md#web-route-reference).

## Operator controls

### Native app interaction log

`shaft ux` summarizes the last seven server-local arrival days, including today. Use `--days N` to change the
period, `--surface iphone|ipad|mac|carplay` to select a surface, and `--json` for JSON output.
The report covers sessions and foreground time, screen visits and durations, controls, waits, requests,
main-thread stalls, taps without a recorded effect, repeated taps and screen transitions. A tap counts as
unmatched when the same session has no recorded effect within one second. Controls, composer and voice events,
window and link notices, and entering or leaving a screen count as effects. A burst starts with three taps on the
same screen within 1.5 seconds. Overlapping bursts count once.
Foreground time follows the phone when both phone and CarPlay are in front. The report counts late reply waits
separately and omits them from timing statistics. App versions from before late waits were flagged can report
reply waits that are too long. Expected `409` responses for `GET /screen/work`, `POST /chat/*/seen` and
`POST /chat/*/stop` appear on a separate line from request failures.
Controls without a catalog key show their source place. When the checkout's first-parent history resolves
the app build and source file, the report also shows the source line.

`shaft ux raw [--days N]` prints deduplicated JSON lines for the same period.
`shaft ux clear` deletes the server's daily interaction logs after the operator types `ux` to confirm.
Use `shaft ux clear --yes` for a scripted clear.

### Contacts

`shaft contacts` shows setup, mailbox and hold status and lists local contacts by ID. Under each contact it shows
the names of enabled topics and their document counts. Use the paired app to manage the contact's card and
approve or reject messages that wait for the operator. See [Contacts](integrations.md#contacts).
`shaft contacts setup` installs the encryption dependency in its own environment.
`shaft contacts mailbox set <origin>` configures a public HTTPS mailbox and reads its admin key from standard input.
`shaft contacts mailbox off` removes the admin key and disables new invitations from that server.

`shaft contacts stop` holds contact polling. `shaft contacts resume` releases it.
`shaft contacts remove <id>` hides the contact and retires its channel. The scheduler retries retirement if the
mailbox is down. Create invitations and compare codes in the paired app.

### Other operator commands

```text
shaft top
shaft recap [names]
shaft work [name]
shaft work file <name>
shaft alerts [dismiss ID…]
shaft waits <name> [close <id>]
shaft docs <name> [show PATH | set PATH --file F --expect-sha SHA]
shaft docs <name> rm PATH --expect-sha SHA
shaft docs <name> comments [PATH] [--sync]
shaft archive [list]
shaft archive add <name> PATH
shaft archive folder <name> [FOLDER] [--off]
shaft archive access <name> [(SECTION|all) (read|propose|write|off)]
shaft archive sections
shaft archive section TITLE
shaft archive section SECTION TITLE
shaft archive section SECTION --off
shaft archive move ID SECTION [--yes --seen TOKEN]
shaft archive show|versions ID [N]
shaft archive trash|untrash ID
shaft archive delete ID --yes
shaft archive moved ID PATH
shaft archive lead <name> PATH
shaft archive release [<name> [PATH]] [--yes]
shaft archive proposals <name> [ID]
shaft archive accept|discard <name> ID
shaft archive backup|backups
shaft archive export FOLDER
shaft archive check [FOLDER]
shaft archive restore BACKUP|FOLDER --dry-run
shaft archive restore BACKUP|FOLDER --yes
shaft config <name> [set KEY=VALUE…|unset KEY…] [--expect KEY=VALUE] [--expect-unset KEY]
shaft drive <name> [set --file F|remove] --expect-sha SHA
shaft drive <name> proposals
shaft drive <name> accept <id> --expect-sha SHA
shaft drive <name> reject <id> --reason "…"
shaft settings [set KEY=VALUE…|unset KEY…] [--expect KEY=VALUE] [--expect-unset KEY] [--json]
shaft limits [name] [cloud-cap <usd|off>|consult-cap <usd|off>]
shaft tools <name> [on|off <tool>]
shaft orders <name> [list|add TEXT|drop ID] [--json]
shaft actions <name>
shaft actions <name> restore reversible|staged|irreversible
shaft actions <name> overreach <action-id>
shaft actions <name> approve <proposal-id>
shaft actions <name> reject <proposal-id> [--reason over-reach]
shaft pause [name]
shaft resume [name]
shaft check [name]
shaft list
shaft kill <name> [--wait S]
shaft delete <name> [--yes [--unsaved TOKEN]] [--no-archive]
```

`shaft top` opens the terminal panel. Its tabs cover overview, instances, judges, trials, benchmarks,
self-changes, messages, costs, services, and transcripts. `?` lists keys, and `--once` prints a snapshot.
Transcripts include finished cycles, sleeps, reflections, and conversations. `f` filters them, and `t` shows
conversation thinking. `c` starts a cycle after confirmation; `x` dismisses the displayed alerts without confirmation.
Pause/resume (`p`), sleep (`s`), update (`u`), and kill (`K`) ask for confirmation and run the matching CLI command.
The cycle and sleep actions are available in the terminal and web panels when the instance is `idle` or `in conversation`.
On the instance tab, `D` deletes after the operator types the instance name.

`shaft recap`, also the panel's `a` key, writes one-line recaps from each instance's records. It uses
`SHAFT_RECAP_MODEL`, default `claude-haiku-5-5` (any model the supervisor can call: Claude, OpenRouter, a priced
`custom/` model or a `codex/` plan model), and records usage under recaps. `shaft alerts` lists open
alerts or dismisses the given IDs.
`shaft alerts <name> [list|cancel <id>] [--json]` lists or cancels an instance's urgent alerts.
The JSON answer includes alerts in force, up to 20 ended alerts and the paired iOS devices' Time Sensitive settings
([app API](app-api.md#1863-urgent-alerts)). Ask the instance in chat to arm an alert for a specific event.
In the SHAFT app, open the chat's ⋯ menu → Settings for <instance> → Urgent alerts to cancel it.

`shaft waits <name>` lists what an instance waits for from others, with its deadlines; `close <id>` ends one.

`shaft work [name]` lists filed autonomous work and filing errors (all instances by default).
`shaft work file <name>` files pending cycles and operator promises using `SHAFT_WORK_MODEL`. The supervisor
starts this command after a live cycle, and reading Work in the app can start it in the background.

`shaft docs` lists, shows, writes, or deletes documents under `notes/docs/`. Writes and deletions require the
expected SHA; use `none` for a new document. The next instance run commits the change. Deletion retains
comment threads. `comments --sync` rewrites the read-only `notes/comments/PATH` copy from the supervisor
store.

`shaft archive` is the document archive ([architecture](architecture.md#the-document-archive)): documents kept with
all their versions and comments after their file or their instance is gone. `add` prints the document's id, which the
other verbs take. `folder` keeps a folder of `notes/docs/` (all of it without FOLDER): its documents enter now and new
ones by themselves, until `--off`. `versions ID N` prints that version. `delete` works only from the trash. `moved`
says which file a document continues in. `check` reads all of the archive back. Restoring a file listed by
`backups` keeps the previous archive in `.supervisor/archive/before/` for four weeks and takes in what the
documents' histories still have. Documents deleted for good here stay deleted.

`sections` lists section ids, document counts and readers. `section TITLE` makes a section and prints its id.
`section SECTION TITLE` renames it and `section SECTION --off` deletes it if it has no documents, including in the trash.
`access <name>` lists grants. Add a section id or `all` and a level to give access, or use `off` to take that grant back.
`all` includes sections made later. `move` shows how access would change and who keeps the file. Add `--yes` to move it.

`export FOLDER` takes in recent changes and writes a new folder. Open its Markdown files without SHAFT. It must be in
an existing folder where no instance can read: in your home folder or on another disk, outside SHAFT's own folder, any
shared one and the cloud drives. An export that was killed leaves a folder whose name ends in `(unfinished …)`: delete
it. An export leaves 10 GB free on SHAFT's disk, or is refused. `check FOLDER` checks all the files and reports the counts. `restore FOLDER --dry-run` also reports what would
come in, what would be left out, and whether the local archive is empty. A dry run with BACKUP verifies the backup and
prints its counts. `restore FOLDER --yes` needs an archive with no documents, including in the trash. A missing
archive file is fine. It goes on keeping the folders it kept already. If the file is damaged, put a backup back or
move `archive.db` away first. Documents deleted for good here stay deleted.

`shaft config` edits instance configuration in one write and commit. Expected values prevent concurrent edits
from being overwritten. `shaft settings` lists supervisor settings with their source and default, or edits
`.supervisor/settings.env`. See [configuration](configuration.md).

`shaft drive` reads or edits an instance's purpose with compare-and-set protection. `proposals` lists sleep's
proposals. `accept` applies frozen proposed text with the same expected-SHA check; `reject` records a reason.
Proposals are `notes/drive-proposals/<id>.md`; decisions are `<id>.decision.json` in the same folder, visible to the instance. Check each proposal's registered
behavioral predictions. Test prompt changes as `shaft/prompts.py` trial candidates; trials cannot target
drive.md. See [drive proposals](architecture.md#projects-and-drive-proposals).

`shaft limits` shows the instance's wake interval and shows or sets the operator's daily spending caps.
The cloud cap defaults to $8 and the consult cap defaults to $3. Use `off` as the selected limit's value to
restore its default.

`shaft tools` controls supervisor-tool availability in supervisor-owned state. Instances cannot restore a
disabled tool. `shaft orders` lists, adds, or drops standing orders shown verbatim in runs and conversations.
The listing includes per-order refusal counts. An instance can record an order heard from the operator with
`record_order` and cite the message file or conversation ID. Up to 40 orders can be in force. The operator can drop one directly
or ask the instance in chat to drop or replace it with `drop_order`. The listing shows who dropped it, the words
of the request and its replacement. Add the dropped text again to restore it with a new id. Put `--` before a text that contains options. The `--json` option
returns the current and 20 most recently dropped orders, with the same fields as the app API (§18.6.2).
Orders and held corrections are
checked on messages to the operator or another instance, mail drafts and updates, and calendar creation,
moves and responses. `http_request` and `run` are not checked.

`shaft actions` shows class states, history, and proposals. `restore` restores a class's initial rule.
`overreach` marks a recorded action out of bounds and demotes its class once. `approve` submits a frozen
proposal once. Ordinary rejection does not demote a class.

`shaft pause` and `shaft resume` control operator pauses. `shaft check` runs an instance's test gate, and
`shaft list` lists instances. `shaft kill` pauses an instance and stops its active work, including replies,
jobs, batteries, and trial replays. A live run still settles its journal, gate, and commit. It waits up to
`--wait` seconds, default 120. Resume removes the pause.

`shaft delete` removes the instance folder, branch, mind store, supervisor records, and Telegram token. It
also removes probation history, saved head verdicts, idle exits, unrecorded-order findings and locks, and its
provenance and episode indexes (`supervisor/delete.py`, `own_files`). Its broker log lines are removed from both
the live log and the gzip archives. It
refuses active instances; kill first. It asks for the name unless `--yes` is set. By default it archives the
mind store, branch bundle, supervisor records, purged shared-record rows, and instance folder in
`.supervisor/deleted/<name>-<stamp>.tar.gz`, with `RESTORE.md`. The folder excludes `.git`, `.venv`, `.uv`,
`.tmp`, and `__pycache__`; the provenance and episode indexes are removed and can be rebuilt from the archived episodes. The Telegram bot token is excluded; instance-owned secrets in the folder are included. `--no-archive` skips this archive.
Its documents in the document archive stay there with their last text. When the archive keeps some of its documents, the
command first lists every one that is not in it or not up to date there, with why, before it asks for the name. With
`--yes` it refuses instead and prints a token: `--unsaved TOKEN` agrees to lose just what that list names. A refused
delete leaves the instance as it was. The name can then be reused.

Operator pauses lasting `SHAFT_PAUSE_ALERT_HOURS` (default 3, 0 = off) appear in `shaft alerts`, `shaft top`
and the web overview. Each has a stable `pause:<name>:<since>` id and the resume command; a global pause names
all instances and uses `shaft resume`. The web service also pushes each long operator pause once to paired
devices, opening `/overview`, and saves pushed ids in `.supervisor/web/pause-alerts.json`. Resuming removes
the alert and drops its saved push id on the next loop.

## Maintenance

```text
shaft mind status|backfill|check|cutover|guard [names…] [-n N]
shaft dataset|finetune [name]
shaft migrate source --to HOST [--check]
shaft migrate target [--check]
shaft browser [install [--playwright X.Y.Z]]
shaft deploy TAG --json [--services-only]
shaft deploy --check [--local] --json
shaft recover [name|--all]
shaft redact <name>
shaft watchdog check
shaft finetune <name> --evaluate <adapter>
shaft mind backfill|check [names…] --project PATH
```

`shaft mind` inspects and migrates private mind stores. `cutover` requires one idle instance. `guard` installs
the pre-push hook. `backfill` and `check --project PATH` can operate on a mirror clone instead of the running
project.

`shaft dataset` exports experiences. `shaft finetune` trains a judged MLX LoRA adapter. Training accepts
`--iters N` and `--min-examples N`, default 20 examples. `--evaluate` evaluates an adapter.

`shaft browser install` installs browser support, optionally with a specific Playwright version. `shaft
recover` writes up unfinished conversations. `shaft redact <name>` scrubs configured secrets and credential fields
from the instance's journal, episodes, and messages under its run lock.

`shaft watchdog check` is run every 5 minutes by `com.shaft.watchdog` to check the scheduler heartbeat. After 15
minutes of observed trouble it tries once to start a stopped scheduler. It alerts via APNs if the scheduler stays
unhealthy.

`shaft deploy TAG --json` moves this checkout onto release `TAG` as [deploy](deploy.md) says, one JSON line per step:
it fast-forwards main and the template worktree to `TAG` and `template-TAG` (refusing a dirty tree or a
non-fast-forward), updates the instances, asks the scheduler for a drain-restart, and restarts api, web and telegram
only when no reply is running or queued. If Telegram is due for restart, its conversations must also be closed.
If either condition blocks a restart, it ends with a `waiting` step. `--services-only` retries that part.
`shaft deploy --check --json` names the newest release on origin it could move to, and a deploy left unfinished;
`--local` names only the unfinished deploy, without asking origin. Run again, `shaft deploy TAG --json` finishes an
unfinished deploy from the step it stopped at. The Mac app's Update server runs both.

`shaft migrate source --to HOST` guides migration to another Mac over SSH. Enter runs each step, `q` stops,
and completed steps resume later. There is no `--yes`. On the new Mac, `migrate target` repairs paths,
rebuilds environments with the Python that runs `bin/shaft`, restores services in their recorded exposure
modes, and checks instances. The Mac app's `.runtime` moves with the checkout. Local-only services need no
Tailscale login. The target requires the source manifest. Both `--check` modes run read-only checks.
See [migration](migration.md).

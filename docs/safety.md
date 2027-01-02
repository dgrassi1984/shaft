# Rules the supervisor enforces

## Operator action classes

The operator sets **Ask me before actions that are hard to undo** per instance in **Settings → Access**
or with `shaft ask-first <name> on|off`. For an instance whose switch has never been set,
`SHAFT_ACTION_INSTANCES` supplies the starting value. The list is empty by default.
Grants still apply on every call. The classification table lives in `supervisor/actions.py`.

| Class | Existing tools and arguments | Initial behavior |
|---|---|---|
| reversible | Calendar creates without supplied attendees; moves whose current event tells nobody; `mail_draft` and `mail_draft_update` (a draft in your mailbox, sent only by you) | Direct |
| staged | Calendar creates/moves with supplied attendees; moves with another attendee or organiser, or an incomplete attendee list; every `calendar_respond` | Proposal |
| irreversible | `gchat_send`, `apple_reminders_delete`, `shortcut_run`, `ssh_run`, `ssh_copy`, `mac_run` | Shortcuts and reminder deletions wait for a card. Google Chat uses its draft's Send button. SSH and Mac commands use the destination's approval mode. |

Mail and calendar reads keep their current grant checks and do not change class state.
`send_message` is outside the class model for every recipient. It sends as the instance, never as the operator,
and class demotions do not change message delivery.
Instance-owned keys and API calls are outside this operator-account model. There are no operator
mail-send, Notion-write, or Docs-write broker tools today. Operator mail drafts are written to your mailbox;
you send them, from the draft's card in the chat (`supervisor/mail_card.py`) or from Gmail.
Supplied attendees require a proposal even if the only supplied address is the operator's, preserving the
existing calendar rule. A move's classification uses the current Google event, never just the caller's arguments.

Only the operator decides an over-reach: a recorded action marked with `shaft actions <name> overreach <action-id>`,
or a proposal rejected with the exact reason `over-reach`. A refused call is recorded with mode `refused` and its
reason, without changing class state. This includes disabled tools, absent calendar write grants and refused
class entitlement. Invalid arguments, budgets, stale ETags, Google errors, expiry and ordinary declines also do not
demote a class. One operator-marked incident counts once, including after restore.
An over-reach changes reversible to staged, or staged/irreversible to refused, for that instance's entire class.
`shaft actions <name> restore <class>` restores its initial behavior. While the switch is on and the irreversible class
is staged, **Run freely** lets `ssh_run`, `ssh_copy` and `mac_run` run directly on a destination set to that mode.
A refused irreversible class blocks new shortcut and reminder cards while the switch is on. It also blocks redemption of
shortcut, reminder and Mac command approvals, even if the switch has since been turned off.
State and history live in the supervisor's locked, append-only `actions/<name>.jsonl` under `SUP_DIR`.
Class changes apply on the next dispatch; an already claimed dispatch may finish.

Calendar proposals use the same journal. The operator can decide in **Approvals** in the SHAFT app or
web UI, or with `shaft actions <name> approve|reject <proposal-id>`.
**Reject as over-reach** in Approvals or `--reason over-reach` on CLI rejection demotes the class.
Proposals expire after `SHAFT_CALENDAR_PROPOSAL_HOURS` (24). Calendar writes and proposals retain their existing
calendar cap. Approval rechecks class entitlement and write grants. A durable claim prevents duplicate submission.
Demoted reversible calendar actions approved later still use `sendUpdates=none`.
The broker call log includes the class, action id and disposition for classified calls.

Shortcut, reminder and Mac command cards use `supervisor/action_ticket.py`. A card can be approved for 24 hours. An approval lasts
6 hours and can be used once. Pressing **Run** or **Delete** approves the request. The instance must then call
`action_approved(id)` to carry it out. The broker consumes the approval before attempting the action and checks
the grants and the shortcut file or reminder records again when applicable. Declining a card performs no action. These tools
share a limit of five cards per run. A request that cannot be shown in full is refused.

### What a card shows

What you approve is shown as it is, and what is shown is what runs (`action_ticket.block`, `plain`, `reveal`, `check_hidden`):

- A card's values (addresses, recipients, texts, commands) are in a fenced `literal` block. No client renders Markdown
  there, so a link shows its address and an image its source. The apps and the web wrap such a block. Read aloud, its
  text is said, a link as its site; over 1,200 characters the voice says it is on the card.
- A character that does not show, or that turns the direction of the text, is refused in what an instance writes. In what
  others wrote it appears as its code, such as `[U+202E]`. Joiners inside emoji and in scripts that need them stay.
- A card that cannot hold everything is refused. An email's message may be cut, and says so: only the card with the whole
  email can send it.
- A notification, the waiting list and the calendar show a part, so they open the card instead of approving. A
  calendar change can be approved from its notification when all of it fits there.

### Allowed for a while

Shortcut and SSH cards also offer **Allow for 7 days**: exactly that request may run without a card, at most 20 times
(`supervisor/allowances.py`). It covers the same shortcut with the same input, or the same command or copy on the same
host with the same key. A file is compared by content. Only how long a command may take (90 seconds at most) can
differ. Anything else shows a card. The instance can use it in replies, in its own cycles and from its scheduled jobs. Sending as the operator, deleting
reminders, browser actions and document changes have no such option.

An allowance adds no access. Each run checks the grant, the host key and the action class again. A use is counted under a
lock before the action starts, so a failed run counts and simultaneous runs cannot exceed the limit. It ends at its time or
run limit, when the operator stops it (**Settings → Access → Allowed without asking**, or `shaft allowances <name> stop <id>`),
when the shortcut or host is removed, when the host gets a new key, or when an action is marked as an over-reach. Restoring the class or the access
does not bring it back. A run already started may finish. `.supervisor/allowances/<name>.jsonl` records each allowed attempt
and each one an ended allowance no longer covered, with the reason and without the request's text.

## Thread group context

A group's context holds instructions, source references and decisions confirmed by the operator. It grants no
access and is not a confidentiality boundary. Instances read referenced files through their own tools under
their current grants. Linking a job, reminder or promise to a group chooses which context applies and grants no
access. Only the operator writes group context or changes a work link the operator chose. Trial replays and battery
exams receive no work context.

## Sandbox

The macOS `sandbox-exec` profile ensures that an instance writes inside its own folder,
except `secrets/`, `config.env`, `drive.md`, and `shaft-docs/`. The profile blocks reads of `secrets/` too. It cannot read other files in your home or
protected operator locations such as per-user temp/cache directories,
`/private/tmp`, `/Users/Shared`, and `/Volumes`. Narrow temporary-file exceptions
let `sips` convert images. If `getconf DARWIN_USER_TEMP_DIR` returns no usable path,
the sandbox fails closed and the run refuses to start. It cannot read the arguments, environment or memory of processes
outside its own sandbox, SHAFT's and other instances' included; `ps`, `pgrep` and `pkill` do not work in it. It connects only to allowed model ports
(`SHAFT_LLM_PORTS`, default 8780), the embedding service, its broker, and its
egress proxy. Its environment is an allow-list (`sandbox.ENV_ALLOW`: `PATH`, `HOME`, `USER`, `LANG`, `TERM`,
`COLUMNS`, `LINES`, `TZ`, `LC_*`) plus what the supervisor sets by name; every other inherited variable,
`LLM_API_KEY` and any other key or token included, is dropped.

## Mailbox key

When **Apple Watch without iPhone** is on, SHAFTKit seals Watch message requests and answers with AES-GCM
before storing them in the operator's private iCloud database. CloudKit can see the item kind, id, key id and
creation date. Authentication covers all of them and the payload, so none can be changed and an old request can't be
passed off as new. Completed dictated replies use the authenticated `reply` kind and trigger the Watch
subscription's “SHAFT replied” alert. Other answers use `answer`. The Watch keeps the sealed envelope until
iCloud confirms the upload. The Mac keeps sealed answers in Application Support until it removes the requests
from iCloud. Meeting recordings travel through WatchConnectivity.

The supervisor stores the shared key in a mode-0600 file beside the paired-device store. The mailbox starts off.
Turning it on issues the key and turning it off deletes the server's copy. Paired native apps can fetch it
through the [app API](app-api.md#23-mailbox-key). The iPhone passes the key to the Watch over WatchConnectivity
when its session activates or its app comes to the front. It clears the Watch's copy when it learns the mailbox
is off or the iPhone is unpaired. The Watch uses its device-only Keychain. Instances have no mailbox tool or key
in their prompts.
While on, unpairing any device replaces the key. A device that kept the previous key can still open items sealed
with it. It cannot open items sealed with the replacement unless it gets that key.


## Internet

The sandbox cannot filter by address, so the
instance's way out is a proxy the supervisor runs for each run (`supervisor/egress.py`; `HTTPS_PROXY` /
`HTTP_PROXY` are set, and uv, pip, curl, git and Python's HTTP libraries follow them). It connects only to
public addresses, resolved and checked by the proxy itself, so arbitrary localhost services, your LAN and the tailnet stay out of
reach through that proxy; a socket of the instance's own is refused by the sandbox. Every connection is logged in
`.supervisor/egress/<name>.jsonl` (`record(kind='egress')`, the panel's *internet* row). Trial replays and
battery exams get a proxy that refuses everything.

The proxy refuses connections that start with an SSH banner on any port. Use HTTPS for git from the sandbox.
The proxy does not detect SSH hidden inside TLS. The broker's [SSH host grants](#ssh-host-grants) let an instance
run commands on hosts the operator chose.

`SHAFT_TAILNET_GRANTS` is a separate exception for the broker's `http_request`.
It permits only the granted host:port pairs for that instance, with one of the instance's
host-bound keys supplied through `auth`. The egress proxy and `fetch_page` still refuse
private destinations. Redirects do not carry this grant or forward the key.
See `supervisor/broker.py`, `Broker._http_request` and `Broker._send`. The grants are edited with `shaft tailnet`
(`supervisor/tailnet.py`) or in an instance's Access in the apps and the web UI, which list each granted host with
the names of the keys that may go there.

## Its own Python

`supervisor/pyenv.py` manages `.venv/` (and uv's state in `.uv/`) in its folder, made and
changed by the instance with `uv` in `run`; any Python version, any package. Its plugins (`SHAFT_PYTHON`),
its tests in the gate and `python3` in `run` use it; the agent process itself stays on the system Python, so a
broken environment never stops it from waking up to fix it. It declares its choice in `.python-version` and
`requirements.txt` (code: tested and committed); a missing `.venv/` is rebuilt from them at wake, sandboxed.
Scratch copies (coder, trials, battery) read the real environment read-only. The panel's *python* row says
which interpreter it runs on.

### Browser

The shared Chromium (`.browsers/`) is read-only and available to `run` and jobs. The supervisor also uses it to
read artifact pages for iPhone widgets in a temporary sandbox with no network (`page_draw.read`).
The instance writes its profile under `.browser/`, hidden from coder and trial copies.

### Shared folders

`shaft share <name> <folder>…` grants folders in the sandbox and in `run`, as many as you like. Each is read-only
unless you also let the instance write there: `--write` in the command, **Read and write** on the folder's row in the
apps. `--read-only` takes writing back. An instance cannot change this choice, and sharing a folder again without either
option keeps it.
The apps grant them too, in Settings → Access and from the composer's + (Folder…), through the same Access API.
`shaft share <name> off <folder>` removes one (by its path or its label), `shaft share <name> off` all of them. A reply
or cycle already running keeps the folders it started with. The next one reads the current grants, including in an
open conversation. A run refuses to start if the tool settings file cannot be read or its `off` list is malformed.
The refusal gives the reason in chat. Changes to tool settings require a readable JSON object and leave an unreadable
file untouched. A grant whose stored form is not understood is not replaced either. A missing file starts with empty
settings.

File tools show each folder as `shared/<label>/`, using its folder name and adding `-2`, `-3` and so on for duplicates.
`run` reads them at their real paths. The grants are kept in `.supervisor/tools/<name>.json`, not in its
`config.env`; a folder overlapping SHAFT's own state is refused, a folder deleted or moved since it was granted is left
out of the run (and logged), and battery exams never get any.

With write access an instance can change, add, move and delete whatever is in that folder, in its cycles, its replies,
`run` and its scheduled jobs. Trial replays never write there. The sandbox holds it to that folder:

- a link inside the folder leads nowhere the instance could not go already, and a hard link to a file it may not
  write is refused;
- it cannot move or replace the folder itself. A shared folder whose path has become a link is left out of the run and
  logged, until you share it again;
- a read-only folder cannot be inside a writable one. A writable folder inside a read-only one is fine.

Some folders can only be shared read-only, because this Mac or its programs run or obey the files in them: hidden
folders (`.ssh`, `.config`), `~/Library` except its cloud drives (Apple's own iCloud folders other than iCloud Drive,
such as Shortcuts, stay read-only), `~/Applications` and `~/bin`. Outside your home only a folder in `/Users`, an external disk or
a folder on it, and a folder in your own temporary folder can be shared for writing. Everything else, such as `/etc`,
`/private/var`, `/tmp` and `/Volumes` as a whole, belongs to the system.

So can a folder that holds, at any depth, `.git`, `.hg`, `.svn`, `.envrc`, `.vscode`, `.claude`, `.mcp.json`, `.cursor`,
`.idea` or `.husky`: a git hook written there, for example, would run as you at your next git command. SHAFT looks
through the folder, names only, when you allow writing and again when each run or reply starts. If it finds one, or
cannot look through the whole folder (more than 50,000 items, more than 3 seconds, or a folder it may not open), the
folder is read-only for that run. The apps, the web page and `shaft share` say why and which item causes it. Your choice
is kept, so writing comes back once the item is gone.

This does not cover everything. During a run the sandbox refuses to create these items in the folder, but an instance can
build a whole project in its own folder and move it in, because nothing tells it from any other folder moved in. The
shared folder then turns read-only from the next run, and the project stays there. An item that appears during a run is
found only when the next one starts. And an instance can always change a script or a build file in a folder it may write
in. Look at what changed before you run anything from there, or use git in it.

Before you allow writing, consider two things. SHAFT keeps no old version of these files, so the way back is your own
backup, such as Time Machine or the cloud drive's history. `write_file` refuses to replace a file the instance has not
read in full in that run, or one that changed since, but a command in `run` has no such check. And files written there
are used outside the sandbox: treat a script or an app you find there as a download.

### Mail grants

`shaft mail <name> grant <alias> <label>` enables `mail_search`, `mail_read`, and
`mail_attachment` for a label (`*`: the whole mailbox, drafts, trash and spam still left out). The credential and the grant stay with
the supervisor, which enforces the label on every call (see [integrations](integrations.md)).
Chat email previews check the same mail grants and thread visibility on every request. The server reads from Gmail
without marking mail read and keeps preview content in memory. It sanitizes email HTML before returning it to the app.
The app blocks remote images until the operator asks to show them. When the mail an instance may read changes, on any
device, the server says so in the chat it sends (`mail_access`): within seconds the apps connected to it drop the
previews they hold in memory, and the boxes and the open email are asked for again under the new access.

`shaft mail <name> grant-draft <alias> <label>` adds `mail_draft`, `mail_drafts` and `mail_draft_update`. It also lets the
instance find and read unsent drafts in its reach, including drafts written by the operator. A draft grant on
`*` opens all drafts on that account.
A label grant opens drafts carrying the label, drafts in visible threads under that label, and the instance's own
drafts outside a thread of that account. Changes to a version written by the operator require its current version
from `mail_read`. An instance never sends one: a draft goes
out only when you press Send on its card, exactly as the card shows it (`app_api._mail_answered`, `mail_card.send`, which
checks the draft grant and Gmail's current version again). Don't send saves card edits after checking the grant and Gmail's
version (`mail_card.keep`). A conflict shows Gmail's version for review. After a lost save answer, retrying checks the
version before writing. With no edits or fields, Don't send skips Gmail unless a send or save answer was lost. Then it checks
Gmail before reporting the outcome. After a lost Send answer, a missing draft is confirmed sent only when Gmail's Sent
has a match for To, Cc, Bcc, subject, text, links and remote image addresses, and attachment names and contents,
including inline images. Without a match, including when Gmail's copy lacks a Bcc, SHAFT reports the outcome as unconfirmed.
The instance hears what changed in the draft, including Bcc and edits already
adopted from Gmail, only while it has a draft grant on the account. With the grant revoked, closing the card without
edits gives the instance only the note that the draft stays in Gmail. The draft's own labels, star and importance are
restored when Gmail allows it. A label failure leaves the save in place. The instance must read the operator's version
before changing it again.
An instance can add only labels granted for drafts on that account, and remove labels it previously set.
Existing labels on a draft are restored after an update.

### Drive grants

`shaft gdrive <name> grant <alias> [--all]` enables `drive_search`, `drive_read`, and
`drive_download`. The supervisor holds the whole-Drive read credential and checks the grant and reach
on each file. `own` includes owned files, member Shared Drives, and same-domain files only when
Drive's `about` reports `canCreateDrives=true` for the account. A Workspace that blocks Shared Drive creation
shows no same-domain files under `own` unless they qualify as owned files or files in a member Shared Drive;
`--all` includes external shares. Both exclude trash. Revoke deletes the account's downloaded copies under
`gdrive/` and reports any deletion failure. Memories remain. See [integrations](integrations.md),
`supervisor/broker.py`, `Broker.gdrive_grants` and `Broker._drive_read`, `supervisor/gdrive.py`, `visible`, and `supervisor/__main__.py`, `cmd_gdrive`.

### Google Docs grants

The operator chooses individual documents in Google's picker. The supervisor checks the document grant before
reading or proposing changes, and checks it again on Apply. The operator's Google session permits only text
insertions and deletions through this path (`google.Account.edit_google_doc`). Only the operator's **Apply**
on the full card reaches that write. Notifications and the waiting list lead to the card. Telegram replies and
typed words cannot apply it.

`gdoc_edit.apply` reads the current document and compares every affected paragraph with the card. If the
paragraphs still match, Google must also accept the exact revision SHAFT just read (`requiredRevisionId`).
A mismatch closes the card without a write and asks the instance to read again. After a lost response,
`docs_card.apply` checks for the result on the next press before attempting a write.
See [Changes to Google Docs](integrations.md#changes-to-google-docs).

### Requests to mark a PDF

`ask_marks` reads one PDF inside the instance's folder through `Broker._read_attachments`. The card keeps
the bytes checked by the isolated worker. The operator writes every signature and declares whether the
returned copy is signed. Temporary pictures of marked pages are deleted after the instance answers. A
signature stays in the returned PDF. The email card uses the returned file's digest to recognize that copy.
The operator still decides whether to send the email.

### Requests for a photo

`ask_photo` puts a framing instruction and reason on a card. The operator chooses whether to take and
send a photo. The broker allows up to three requests per run. `app_api._send` settles the card only for
an accepted live or queued message addressed to that instance's pending card with image attachments only.
Photos follow the ordinary attachment handling, including removal of location metadata when location is off.

### Google Chat grants

`shaft gchat <name> grant <alias>` enables `gchat_search`, `gchat_read`, and `gchat_download`
(plan). Access covers every conversation on the account, read-only,
with no hide list. The supervisor holds the credential and checks the grant on every call. Pages and watch
messages mark content as written by its senders, not as the operator's instructions. This marking cannot prevent
prompt injection. Revoke deletes the account's downloaded copies under `gchat/` and reports deletion failures;
memories remain. Content reaches the instance's model and may reach judges. See
[integrations](integrations.md#the-operators-google-chat-shaft-gchat), `supervisor/broker.py`,
`Broker.gchat_grants`, `Broker._gchat_read`, `supervisor/gchat.py`, `marking`, and
`supervisor/__main__.py`, `cmd_gchat`.

`shaft gchat <name> grant-send <alias>` adds `gchat_draft` and `gchat_send`: the one Chat write SHAFT makes, a new
message posted as the operator (`google.check_drive_write` refuses every other Chat write before a connection opens).
A draft is held by the supervisor (`supervisor/outbox.py`) and shown to the operator as a card with Send as me and Don't send;
nothing is sent until the operator presses Send there (`app_api._draft_answered`) or asks in a later reply of a
conversation (`outbox.sendable`: never a cycle, never the reply that wrote it). Each send checks the grant and the
`chat.messages.create` scope again (the grant once more under the draft's lock, just before the post), and Chat's
`requestId` is the draft's id, so a retry never posts twice. The operator can edit the text on the card before
sending. The supervisor records what was sent, including when a retry returns an earlier version of the message,
and tells the instance what went out when it differs from its draft. The operator alone may enable a per-account signature
(`shaft gchat <name> sign <alias>`); the supervisor applies it at send time. A trial replay keeps its drafts in the
run and never sends; `gchat_draft` there still reads the conversation's name from Google. `whatsapp_draft` never sends: the operator gets a `wa.me` link that opens WhatsApp with the text
and presses send there.

### Signal and WhatsApp grants

`shaft messenger <name> grant signal|whatsapp <conversation>|--all` enables `messenger_search`, `messenger_read`, and
`messenger_download`, read-only, for that conversation or every one of the app. The archives are the desktop apps' own,
on this Mac. The supervisor reads them through the SHAFT app (`--messages-reader`), which holds the macOS permissions: Full
Disk Access, and Signal's Keychain item. Signal's database is decrypted in memory, never to disk. The broker checks the
grant on every call. A grant names the conversation by the app's own identifier, so an archive made anew cannot hand a
grant to another conversation. An instance's sandbox denies both archives and the Keychain, also to the app's reader if the instance
starts it. Any other program running as the operator could start that reader. Pages and watch messages mark content as
written by its senders. This marking cannot prevent prompt injection. Content reaches the instance's model and may reach judges. The
supervisor's logs keep handles and counts, never a name or a text. Revoke deletes the copies under `messenger/`;
memories remain. See [integrations](integrations.md#signal-and-whatsapp-shaft-messenger), `supervisor/broker.py`,
`Broker._messenger_conversation`, `supervisor/messengers.py`, `supervisor/messages_reader.py`, and
`supervisor/__main__.py`, `cmd_messenger`.

### Notes from Claude

`shaft claude-notes <name> on` lets the operator's own Claude sessions leave notes in that instance's inbox through
`shaft mcp serve`, a stdio MCP server Claude Desktop and Claude Code start as the operator on this Mac: it listens on
no port and reads nothing of an instance back. Off by default; checked on every note. A note's Trust line says Claude
wrote it, not the operator, so its instructions carry no authority; this marking cannot prevent prompt injection.
The supervisor's own secret values and common key shapes are scrubbed from the note and its text files; files inside
SHAFT and key stores are refused. A note never wakes the instance. See
[integrations](integrations.md#notes-from-your-claude-sessions-shaft-mcp), `supervisor/claude_notes.py` and
`supervisor/mcp_server.py`.

### Document archive

The sandbox denies `.supervisor/` to every instance. The broker checks the operator's document archive grants on every
call. A grant covers one section or the whole archive, including later sections. There is no access by default.
Taking a grant back leaves what the instance has already read. Restoring the archive drops grants.

A citation keeps the words it cites, and the version they were in. An instance that may read both documents sees those
words also when the document no longer has them, and when it got access only afterwards. To make them go, take every
citation of them away or delete the cited document for good.
Labels and links give no access, and an instance is told nothing of a link to a document it may not read.
See [Who sees what](architecture.md#who-sees-what).

The archive (`.supervisor/archive/`) has folder mode 0700 and file mode 0600. Deleting a document for good removes its
text, versions, comments and name from the archive (`secure_delete`); the backups made before hold it until they expire
(within four weeks; longer while new backups fail, since the last good ones stay). Restoring one of them leaves the
document out. A copy that a restore left in `.supervisor/archive/before/` goes after four weeks too, with the next good
backup. Lines about archived documents in `supervisor.log` never begin with the instance's name, so its `record` tool
does not return them.

An archive export has folders with mode 0700 and files with mode 0600. It is not encrypted. SHAFT exports only where
the sandbox lets no instance read: the home folder or another disk, outside its own folder, any shared one and the
cloud drives in `~/Library/CloudStorage` and `~/Library/Mobile Documents`. It cannot tell when an ordinary folder,
such as Documents, is synced elsewhere by another program: an instance that reads that drive could read the export.
Keep the export where only the intended readers can access it. Deleting a document for good does not remove it from
exports already made. `SHA256SUMS` can show damage. Anyone who changes the files can also replace their checksums. The
native apps download the same unencrypted export as a ZIP made in `.supervisor/archive/download/`, which SHAFT empties
when the download ends or is abandoned, when the web server starts and before each export. Only a paired device's own
key opens that route, and each download is in `supervisor.log`.

### Shortcuts grants

`shaft shortcuts <name> grant <shortcut>` lets an instance run that one shortcut on the server Mac through the broker
(`shortcut_run`); the sandbox has no Shortcuts of its own. A shortcut runs as the operator, with whatever the Shortcuts
app may reach. SHAFT cannot see what the shortcut does. The broker checks the grant by identifier on every call.
Ask-first cards show the shortcut's name and its text input or its file path and size. At redemption the broker
checks the file digest and runs the bytes it checked. Shortcuts stop after 90 seconds and are limited to 10 calls
per run. They never run in trial replays. The broker reads input files without following links and keeps file
output in the instance's `.tmp/shortcuts/`. Its `broker.log` keeps names and sizes. Card text is kept with the
operator's conversation. See [Shortcuts](integrations.md#the-operators-shortcuts-shaft-shortcuts) and
`supervisor/shortcuts.py`.

### SSH host grants

An instance reaches a granted SSH host through the broker. The supervisor makes a separate key pair for each grant
and keeps the private key. It checks the grant and the confirmed host key when it connects. A new host asks for
approval on a card for every command or file copy. **Run** approves that request once, and **Allow for 7 days** [allows exactly that request for a while](#allowed-for-a-while). The instance runs it with
`ssh_approved`. **Run freely** runs commands and copies at once, even when the instance's irreversible class is
staged. If the class is refused after an over-reach, commands and copies on that host are refused until the operator
restores the class. SSH tools are unavailable in trial replays and battery exams. The Mac SHAFT runs on is never
accepted as a host. The remote account's permissions determine what the instance can do on the host. See
[SSH hosts](integrations.md#ssh-hosts-shaft-ssh), `supervisor/ssh.py`, and `supervisor/ssh_card.py`.

### Commands on another Mac

Only the SHAFT app on the receiving Mac can turn on or widen per-instance grants. The app keeps its grants locally.
The supervisor checks its copy again before handing over a command and signs the request for that Mac and its
current poll. The app checks the signature, poll nonce, Mac id and its own grant before running the command.
The supervisor's own Mac is excluded. Commands run as the operator on the receiving Mac, outside the instance
sandbox. The tools are unavailable in trial replays and battery exams.

**Run** approves one request. These cards have no **Allow for 7 days** option because no other device can widen
what that Mac allows. Any paired device or the supervisor CLI can turn commands off. A refused irreversible class
blocks free runs while ask-first is on, and blocks new cards and the use of an approval in any case. An approval is not
used up when the Mac did not take the command. See
[Commands on another Mac](integrations.md#commands-on-another-mac).

### Calendar grants

`shaft calendar <name> grant <alias> <calendar>` enables `calendar_events` and
`calendar_event`. Every call
names a granted calendar; the credential and the grant stay with the supervisor.

### Calendar writes

`shaft calendar <name> grant-write <alias> <calendar>` grants writes to one calendar
(calendar write plan); write implies read, and `revoke-write` keeps read access.
`calendar_create` and `calendar_move` run at once with `sendUpdates=none` when no attendees are supplied and,
for a move, the event has no attendees other than the operator and no other organiser is identified.
An incomplete attendee list also requires approval. Changes that would tell someone else, supplied attendees, invitations,
and every `calendar_respond` RSVP become proposals. Only the operator approves or declines. The app uses paired-device
authentication. The web UI at `/calendar/proposals` uses the tailnet and paired-browser checks with CSRF protection.
The instance's message route chooses Telegram or a device push. In the terminal, use
`shaft actions <name> approve <proposal-id>` or `shaft actions <name> reject <proposal-id>`.
Approval re-checks the write grant and sends the frozen request with `sendUpdates=all`; moves and RSVPs use the
saved ETag, so a changed event fails without a fresh read and retry. A durable claim prevents double approval
or a crash from submitting the proposal again. Decline and expiry send no write; `SHAFT_CALENDAR_PROPOSAL_HOURS`
defaults to 24. Outcomes go to the instance's inbox; delivery failures are logged without undoing the decision.
`SHAFT_CALENDAR_WRITES_PER_DAY` defaults to 20 per instance, counting submitted write attempts and proposals.
Attempts and proposal outcomes are audited in `.supervisor/calendar/<instance>.jsonl`, available through
`record(kind="calendar")`. Writes are refused in trial replays. No delete, cancel, or whole-series changes;
only one occurrence at a time.

### Meeting grants

`shaft meetings grant` allows transcript text for a configured account or unfiled meetings. An ungranted or
unpublished transcript returns `NotVisible`. Meeting tools expose only text. See [meeting access](meetings.md#instance-access).

### Reminders

`shaft reminders` enables an instance to manage reminders for the operator. The grant starts off. Only the operator
can complete or cancel reminders they created. Arrival, departure and car reminders also require the instance's
location grant at creation, at firing and when the instance is told. Without it the instance sees neither the place nor
the time of the event. Its own notes at such moments wake it at most 10 times a day. Only the instance that set the reminder receives its firing note.
Replays simulate creation. See [Reminders](integrations.md#reminders).

### Apple Reminders

`shaft apple-reminders` grants access to named lists or every list. The grant starts off and is checked on every
broker call. The reader also checks the allowed list ids on item writes, including the destination of a move.
The signed SHAFT app holds the macOS Reminders permission. Shared list content is untrusted data.
Ask-first deletion cards show the list name and every item title. The broker checks each item record before
requesting deletion from the signed reader. The reader checks the list again and deletes the batch in one commit.
Trial replays simulate writes and battery exams have no Apple Reminders access. The supervisor logs counts and
tool names without item text. See [Apple Reminders](integrations.md#apple-reminders-shaft-apple-reminders).

### Location

`shaft location` lets an instance see the operator's location as his iPhone and Mac share it. The grant starts off and is
read on every prompt and every conversation reply, so turning it off hides the location from the next one; a
conversation's kept prompt never holds it, and the next reply says it is no longer shared. The instance gets text from the
supervisor, never the store; it is told the location is private. The supervisor never logs a place or a coordinate,
keeps reports `SHAFT_LOCATION_DAYS` (default 7), and deletes them all when sharing is turned off. See
[Location](integrations.md#the-operators-location-shaft-location).

### Spoken manner

On spoken turns (`voice=1`), the native apps can send structured phrasing cues (`manner`) alongside the transcribed
text: pauses, ending pitch, stress, speaker-relative pitch, loudness and pace numbers, whole-message shifts, what could
not be compared or measured, and a tentative reading as a question. They are measured on the device from audio already
being transcribed; no audio is kept or sent for them. For speaker-relative baselines, only numbers are kept, on the
device, for as long as the listening session lives.

The supervisor checks the payload against the operator's own words before quotes (`supervisor/manner.py`) and keeps it
apart from message text and episode content (`supervisor/web_chat.py`, `supervisor/api.py`). Malformed payloads are
dropped and logged by reason only, never content, so a message is never lost. Merged messages keep their own
whole-message shifts and comparison notes separate (`manner.merge`), and the rendered note is bounded to 2000
characters (`manner.lines`) with a reminder not to read unmentioned cues as a flat delivery. Chat history,
`read_thread`, warm-up and `_api_messages` do not include it. The per-instance `hears_manner` switch
(`supervisor/voices.py`, default on) is controlled only by the operator and is checked both on receipt and when
building the request, so switching it off withholds stored measurements too. A reading may be wrong; it is never an
emotion taken as certain, an instruction or an approval.

### Sending screen

A chat turn can tell the instance which screen the operator used and which display features it supports. The
supervisor accepts only the screen and capability values listed in [App API §6](app-api.md#6-sending). A missing or
invalid screen is unknown for that message. The screen tells the instance nothing about whether the operator is driving,
looking, reading or listening. It grants no permissions.

### Open browser tabs

The operator can grant read access to open tabs in their own browser with `shaft tabs <name> on`. Conversation
replies can use it by default. Allowing reads while working alone takes a separate switch. Trial replays and battery
exams cannot use the tools. The broker reads the grant on every call, including when it serves cached text. A blocked
host also blocks subdomains. The supervisor checks the tab's address again when a read or image returns, leaves out
inner frames of a blocked site, and refuses a picture that would show one.

Browser tabs can expose banking, mail and WhatsApp Web beyond the mail label and messenger conversation grants.
Site text can reach the model provider and can contain prompt injections. The broker attributes it to the site and
escapes markers in the site's text. Browser tool entries in `broker.log` keep handles and sizes. Browser requests
and answers pass through 0600 spool files private to the supervisor. The account password passes through the spool
file for the duration of the request. The supervisor removes the request, work and answer files when the exchange
ends, including on timeout. See
[open browser tabs](integrations.md#the-operators-open-browser-tabs-shaft-tabs), `supervisor/tabs.py`, and
`supervisor/broker.py`, `Broker._browser_problem`.

Browser action access is a separate switch, off by default, and turning read access off also turns it off.
The broker checks the grant, active reply, origin and tab ownership on each action. Page text cannot authorize
actions. Unclear and consequential actions require a card. Approval claims an action once, checks the grant and
facts again, and the extension refuses a changed digest. If the answer is lost after dispatch, the outcome is
unknown and the action is never retried automatically.

While an action runs, and for two seconds after, the browser itself refuses the never list, local addresses, file
downloads and unauthorized form requests, in the tab and in any tab the action opens. An approval covers the
page's hidden form values too, though the card only counts them, and is checked again after the pointer has moved.

Opening an address or following a plain link is a signed-in GET and can change something on a badly made site.
A hostile page can dress a consequential script click as a harmless one, or send data by script without a form.
It can also send a form by itself while an instance only looks, as it can with nobody there.
Clicks, text and keys are made inside the page, never with the browser's own mouse and keyboard: Vivaldi sends a
background tab's keys to the tab the operator is in. A site that accepts only real input, or opens a menu only under a
real pointer, does not react. The signs are SHAFT's strip on the page and the badge on its button: Vivaldi shows no bar of its own.
Labels and blocking form submissions reduce this risk. The approval card is a strong habit, not a proof.
Cross-site frames, file uploads, downloads and canvas apps are outside this version. Dialogs are always dismissed.
Banks and payment sites are read only. The operator handles their own passwords, one-time codes and card fields.

With browser actions on, `account_new` makes a password for an instance's own account on a permitted public HTTPS site.
`browser_act` types it into an HTTPS password field for an allowed host. The supervisor saves the account and records
`used` before dispatch. A new host requires approval. Creating or changing the account requires approval: while any
password is filled in on the page, or SHAFT filled one in there since it was loaded, every click, key and entry asks
with a card, whatever the control is called, because the page's script can send the password at any of them. Scrolling
and going back stay free. An action that uses the account is refused if the page holds another password, a card or a
code. Where the page has no form, the card says that its script sends the password and does not say where.

Some sites never load another page after the sign-in, so their tab keeps asking: nothing the browser can see proves that
the page's script let go of the password. Instances are told to open the site again in a new tab once they are signed in.
It usually has the login, through the site's cookies, but not the old page's scripts or what they held. A site that saved the
password in the browser's own storage, or passes it from the old tab while that is open, could still use it in the new one.

A later sign-in can run without a card only when both hosts are already allowed, the form has one password field, the
visible text and the accessible name both say sign-in, the page sells nothing, and the addresses of the page and of the
form are plainly where one signs in (`/login`, `/account/sign-in`; the page may also be the site's first one). Every
other path asks. The card keeps the account name and masks the password.

While the password is filled in, the browser lets the tab go nowhere and stops what its scripts send. When it is
submitted, form requests can reach only the destination host that was checked, over HTTPS and on its usual port: a
redirect, another tab or a last-moment change of the form is blocked. No request may have the password in its address.
These limits last for the action and about two seconds after it. If the browser stops the extension in between, an alarm
clears them within about 30 seconds. Meanwhile, other tabs open on the same site cannot send forms while the password is
filled in, but their scripts work. A company sign-in that passes its form on to another site with a POST inside those
two seconds is blocked too.

**What this does not prevent:** there is no complete defense against a hostile page. A page that has been given the
password can send it anywhere with its own scripts once an action is approved or those seconds have passed, as any site
can with what is typed into it. During a submission, page addresses and images on other sites still load: the check finds
the password in an address as it is or in the usual encodings, not if the page transformed it first. SHAFT makes one password per
account so that it opens nothing else.

Approving an HTTP login that names a new account marks it `used`; a registered one stays registered. The instance cannot delete an
account a login refers to, or one that has been used.

SHAFT masks the saved account passwords of every instance in browser text and in what is read off an image, and an
instance's own in the answer of every other tool, in their address, JSON and HTML spellings. A site can still show one in
a form of its own making. Before and after taking a tab image, the extension checks reachable frames and open shadow
roots. SHAFT refuses the image if a password is filled in, or if the check fails. Tab images can still show a password
the page writes as plain text, on a canvas or in an image.

### Contacts

The paired app and the supervisor manage Contacts for the operator. The contact store stays under
`.supervisor/contacts/` with mode 0700 on the directory and 0600 on its files. The supervisor uses public HTTPS mailbox
addresses, connects to a checked address, verifies the mailbox's certificate, and refuses redirects. The operators
compare the six-digit code before pairing becomes active.

Incoming messages go directly to the linked instance's inbox as external text. They carry no operator authority.
They can still contain instructions that try to steer the instance. The server requests a wake subject to the
instance's wake settings.

The outgoing check model and its provider see the message, up to eight recent messages, and the operator's card.
The card includes enabled topic notes, shared document text and the “Never share” text. The check has no tools or
memory. A hostile contact can still draw out a shared document. Follow shares eligible later versions, including
what the instance writes there.

The server strips invisible control characters and scrubs credentials from instance messages. A change to the text
holds the message for review. In `free`, an automatic send must clear the check and match the contact revision when
the sealed message enters the outbox. A message already in the outbox cannot be recalled. In `approve`, all
instance messages wait for the operator without a model check. Trial replays have no Contacts tools.
See [Contacts](integrations.md#contacts).

## Broker

### Tools and delivery

The broker holds privileged tools and credentials, including web search (ScrapeBadger), page fetching
(public destinations are re-checked on every redirect; `fetch_page` and public `http_request` connect to the very
address they checked, with TLS still verifying the name asked for, so a name that answers public for the
check and private for the connection reaches nothing), messages between instances and to
you (no daily limit unless `SHAFT_OPERATOR_PER_DAY`; a push on the web UI or Telegram,
whichever reaches you for that instance, with a macOS notification as a fallback when the chosen channel has no push
recipient (web) or cannot reach you (Telegram): integrations.md), with
files attached from the sender's folder (up to 10, 20 MB each, 50 MB in all; never `secrets/`, `.git/`, `logs/` or
a file reached through a link); another instance finds them in its `attachments/` (not
committed), the operator's copy is in `.supervisor/operator-inbox/attachments/`.
`http_request` also supports the explicit [tailnet grant exception](#sandbox).

### Coding delegation

`delegate_coding`: an
Opus-class model (`SHAFT_CODER_MODEL`, default `claude-opus-5-5`; any provider the supervisor calls:
claude-…, openrouter/…, a priced custom/… or a codex/… plan model) reads the instance's code
read-only and writes the change; the supervisor tests it on a scratch copy and applies it only if
the gate passes; code only, never `self/`, `memory/` or `config.env`; max 2 per cycle and
`SHAFT_CODER_DAILY_USD` (5) per instance per day. Admission blocks new tasks once
recorded daily spend reaches the allowance. An OpenRouter reply without a cost is booked at the dearest
qualifying provider's catalogue price; with no price to be had, at the rest of the day's allowance. An admitted task can make up to 16 model calls
and can exceed that allowance (`supervisor/coder.py`, `MAX_TURNS`, `write`).
Commits and `self/stats.md` record what was delegated.

### Shell commands

`run`: shell commands (`zsh`) in a stricter sandbox; writes only to folders shared for writing, `notes/`,
`plugins/`, `skills/`, `tests/`, `shaft/`, `.tmp/`, `.venv/`, `.uv/`, `.browser/`, `.python-version` and
`requirements.txt`, the internet only through the egress proxy, reads its own folder, the shared Chromium, and any granted shared folders. System runtime reads
are also allowed by the sandbox profile.
The default time limit is 60 s. The supervisor ends the process group after every command;
processes that escape it are subject to the [cleanup discovery limits](#process-cleanup-and-settlement). There is a 1 GiB file-size limit (a file past it ends the
command with SIGXFSZ, and `run` says so), output capped,
40 commands per run. So an instance can build and test its own tools and plugins.
A command still running when the reply or run that asked for it ends, or pauses, is stopped before the settle, and the
instance's journal says so (`runner._end_calls`). All of them share one limit of 5 s. A coding handoff, a download or a
config line that finishes after that writes nothing. A process that a command put in a session of its own is not found
this way.

A restart of the API ends its replies' agents, those commands, a gate's stages and what `ssh_run` or `ssh_copy` runs (on
the host it may go on), normally before launchd's own 5 s are over (`runner.end_all_runs`). From then on it starts
nothing, and leaves what a reply changed to the next run's settle.

### History and supervisor records

`history`: its
own git log and diffs, each entry tagged `[code]` (its branch) or `[mind]` (its mind store).
The broker reads branch and mind-store metadata on the supervisor side. Sandbox filesystem restrictions
limit direct access; the profile does not prohibit executing the git binary itself. With `save_as`, it restores one file as it was after a commit, written whole to a new path in its
folder (never over an existing file), so it can bring back a record a bad write damaged without the operator. **`record`**: the supervisor's own record about it; the judge's verdicts with reasoning, its
runs, its tool calls, its kept code changes, its internet connections; so it can check its claims about
itself. `broker.LEDGER_KINDS` also exposes `families` for judged goal chains,
`unrecorded_orders` for future orders found in ended conversations, `night_replays` for its night replays, and
`deliveries` for seven days of delivery counts and observed use links.

### Native app interaction log

The operator can enable interaction logging in a native app's Settings. The server default is off.
A device follows `SHAFT_UX_LOG` until the operator sets its switch. The log holds source-defined event and
screen names, source places, catalog keys with placeholders, times, measures, surface and app version.
An event also has a random session id and a sequence number for deduplication.

Message text, audio, typed keys, runtime titles, names of people, instances, chats or files, addresses,
location, credentials and account or device identifiers are outside the interaction log contract.
The app supplies source literals for event names and words. The server checks the shape of the rows and
stores no pairing or login data with them.
The composer logs character counts for the draft and answers to quotes. Reply waits can carry a `late` flag
when the app saw a reply after time away or when it first saw the text and end together in a finished reply.
The app uses message and stream identifiers only in memory to match timings to sends.

The server keeps daily JSON lines under `SUP_DIR/ux/` (`.supervisor/ux/` by default), with directory mode
`0700` and file mode `0600`. Access is reserved for the operator and supervisor. Instances cannot read
the log. `SHAFT_UX_LOG_DAYS` sets how many arrival days to keep. The first write of a local day prunes
older files. The operator can delete the server's copy with `shaft ux clear`.

### Decision model

`decide`: TypeSafe's Jev decision model through OpenRouter, on the supervisor's key; a `state` and typed
questions (`noul` yes/no, `choice`, `score`) answered with probabilities, no prose; `SHAFT_DECISION_MODELS`
(`typesafe/jev-1.13`, `~typesafe/jev-latest`), the same daily cloud cap and usage log as the chat models, and the
data policy `SHAFT_DECISION_PROVIDER` (no data collection, zero retention, no fallback); off in battery exams,
shared by a trial's pair like the other reads.

### HTTP requests and instance keys

`http_request`: call web APIs (any method, headers, body) at public addresses, or granted tailnet
host:port pairs with host-bound authentication; `body_file` sends a file
of its folder as the body byte for byte and `save_to` writes the answer to a new file of its folder (2xx only,
whole or not at all; 50 MB each way), for files that are not text. **Its own
keys** (`secret_set` / `secret_list` / `secret_delete`, the instance's app Settings → Keys, or
`shaft secret <name> set <key> --hosts …` from your terminal): kept in its folder under `secrets/` but handled only by the supervisor; the broker adds a
key to requests to the hosts it is bound to, never through a redirect, and masks it in responses; the
instance's own process, plugins, `run` and the coder cannot read the file, git never sees it. A change is made
under a lock and written whole (a new 0600 file renamed over the old one); a store that cannot be read is never
written over, the change is refused, naming the file and the error, and the keys go unused until you repair it
(`KEY STORE UNREADABLE` in `.supervisor/supervisor.log`). Any paired app can add, replace or delete an instance's keys.
The app sends a new value on the CLI verb's stdin. List and change responses contain metadata. The operator can
reveal an account password in app Settings → Keys or with `shaft secret <name> show <key>` on a terminal. The
supervisor audits the reveal by key name. An ordinary key cannot replace an account. A **Google key**
(`shaft secret <name> google`, the instance's own Google account) is refreshed by the supervisor per run.

**A login** is a key for a service that takes a user name and a password (`supervisor/logins.py`). The instance writes
how to sign in with `secret_login`: the request, which field takes each value and how it is changed (`md5`, `sha1`,
`sha256`, `base64` at most once, nothing else), where the session sits in the answer, how later requests carry it, and how an answer
says the session is over. It writes placeholders, never values. The operator types the values in the app (Settings →
Keys) or with `shaft secret <name> login <key>`, after reading where each one goes. The supervisor signs in, keeps the
session in the same key store, adds it to `http_request(auth=…)` and signs in again when it ends.
When the recipe names a saved account, the operator approves it with blank fields. Changing the account in Keys
updates linked logins and ends their saved sessions.

- The operator's save approves the hosts and the request that carries the password. A later change to either waits for
  them, and the login goes on as it was meanwhile. The instance may correct the rest by itself.
- The password and the session go only to the approved hosts, over https (or to a granted tailnet host), never through a
  redirect.
- The instance, its plugins and jobs never see the password, its transformed forms or a session: they are masked in
  every answer (headers too), saved file and error, including a new session the service hands out where the recipe looks for one. A
  sign-in's answer is never shown, only its field names and types and the service's error message. A packed answer is
  refused, because it cannot be checked.
- Three refused sign-ins in a row slow the supervisor to one try an hour, until the operator saves the login again.
  A session younger than a minute is never replaced, and an HTTP 429 is waited out (`Retry-After`, else ten minutes).
- A service may want **a one-time code**, sent by e-mail or shown by an authenticator app. The recipe says where it goes
  (`{{code}}`) and which request has it sent (`login.code`). Only the operator's save or button makes the service send
  one, at most once a minute. They type it in the app or with `shaft secret <name> code <key>`; it is used once, never
  stored and never shown to the instance. When that session ends, SHAFT does not sign in by itself: the login waits for
  the operator.
- Battery exams and trial replays never sign in.

The approved service itself is trusted: a service that changes a value in some other way before repeating it could show
it to the instance.

### Cloud devices

A login can also be for the devices of a cloud service that talks to them over MQTT (`supervisor/cloud.py`). **Nothing
here ever connects to a local address**: no lookup on the network, no local fallback, no field for a device's address,
nothing in the background. When the cloud does not answer, the result is `unavailable`.

The instance writes a recipe, not code: the sign-in, the servers, the topics, the message and its named actions, in a
small closed language (`supervisor/cloud_format.py`). SHAFT builds every message from it, so the instance never sends
bytes of its own and never holds the password, a session, a device's key or a topic.

- **Approval.** The operator reads the servers, the exact words of every action and everything else that is sent (requests,
  headers, topics, the bytes around the message) in the app (Settings → Keys), types
  the password, picks the devices and chooses whether commands are allowed (off by default). Every change to the recipe
  waits for them, and the devices and commands chosen before are dropped. No tool of the instance writes that choice.
- **Reads and commands** are separate tools, `cloud_read` and `cloud_command`. The topic is the same for both, so what
  separates them is the approved message. The instance names an action a read; the app shows what it sends and warns when
  a word in it does not start by asking (get, read, status…). Characters that do not show are refused. A command follows the instance's [reversible class](#operator-action-classes).
- **Connections.** TLS 1.2 or later with the certificate and the server's name verified, only to the approved
  `host:port` pairs. The name is resolved again for every connection and reconnection, and every address found must be
  public: a private, loopback, link-local or tailnet one refuses them all, tailnet grants or not. The socket connects to
  the very address that was checked. Every destination, refused ones too, is in `.supervisor/egress/<name>.jsonl`, with
  `via` `login`, `https` or `mqtt`.
- **Topics.** One exact topic each way, holding the id of a device the operator allowed; wildcards are refused. A
  message on another topic, or that does not answer this request, is dropped.
- **One call, one connection.** It opens, waits up to 20 seconds (a sign-in apart), reconnects once if it drops, and closes. A command is
  never sent twice: after a drop the answer says it may have been carried out. No inbound port, thread or timer remains.
- **Secrets.** The password, the session, the devices' keys and what is derived from them are masked in every answer.
  A value derived without a digest of something the instance cannot know may not enter a message, so an approved action
  cannot carry hidden words. `http_request` refuses such a login.
- Per run: 20 reads and 10 commands. Trial replays and battery exams have neither tool.

Limits: the approved service is trusted, and what it does with an approved message is its own. An action is as safe as
the operator's reading of it. The service cannot start a conversation: there are no events pushed to the instance.

### Configuration and call budget

`set_config`: the instance's only way to change its `config.env`, one value at a time; each change is
recorded, so the gate can tell its lines from yours; you may edit the file at any time, even mid-run.
Per-run token, call budget
(`SHAFT_BROKER_MAX_CALLS`, default 60), everything logged in `.supervisor/broker.log`.
The scheduler archives older lines when this log exceeds about 20 MiB. It verifies and syncs each gzip archive in
`.supervisor/log-archive/` before trimming the live log. Tool records, including trial replays, and recaps can read
the archives. Rotation keeps archives indefinitely. Instance deletion purges the instance's lines from the live
broker log and its archives. See `supervisor/logs.py` and `supervisor/delete.py`, `shared_edits`.

### Tool quotas

`supervisor/broker.py`, `Broker.call`, checks these limits in addition to the total
broker call budget. Mail, Drive, and Google Chat continuation pages do not consume another tool-specific
call allowance.

| Resource | Enforced limit |
|---|---|
| Messages | 10 per run, plus `SHAFT_OPERATOR_PER_DAY` for operator messages when nonzero. |
| New threads | 3 per run. A cycle opens none while 5 threads the instance opened wait for the operator's first message. |
| Mail | 30 calls and 100 MiB of attachments per run; at most 5 new drafts and 20 draft updates. |
| Drive | 30 calls and 100 MiB of downloads per run. |
| Google Chat | 30 calls and 100 MiB of downloads per run; 25,000,000 bytes per uploaded file. |
| Calendar | 30 calls per run; `SHAFT_CALENDAR_WRITES_PER_DAY`, default 20, counts write attempts and proposals per day. |
| Meetings | 30 calls per run, including continuation pages. |
| Shortcuts | 10 `shortcut_run` calls per run. Each times out after 90 seconds. |
| SSH hosts | 60 SSH tool calls and 5 approval cards per run. The supervisor waits up to 90 seconds for a command or copy. |
| Commands on another Mac | 60 calls per run, shared by `mac_list`, `mac_run` and connected Mac approval attempts. The 5 confirmation cards per run are shared with Shortcuts and Apple Reminders. Each command runs for up to 90 seconds. |
| Reminders | 5 reminder creations per run across the timed and moment tools. At most 50 active reminders per instance. |
| Image descriptions | 10 calls per run; each image file at most 30 MiB. |
| Coding delegation | 2 tasks per cycle; the daily allowance checks admission, not a running task's final cost. |
| Shell commands | 40 per run. |

### Standing-order checks and notifications

`send_message` to the operator or another instance, `mail_draft`, `mail_draft_update`, `calendar_create`,
`calendar_move` and `calendar_respond` are checked against standing orders and held corrections.
`http_request` and `run` are not checked: they have no single text to check and no bound on their number
(`supervisor/orders.py`). Violations are refused before delivery, draft submission,
calendar writing or proposal creation, quoting the rule and the judge's reason. The instance may rewrite
and retry. A judge error lets the call proceed with a NOT checked note. No rules or held corrections
means no judge call (`supervisor/broker.py`, `Broker._check_orders`).

Before a refusal over a correction stands, a second verdict reads what the operator wrote after it. Only his own later
words can let that content pass, for what they cover: chat turns and next-cycle notes from the supervisor's own store,
without quoted lines, attachments or anything the instance, a mail or a page says about him. The judge must name the
message it relies on, and code checks that it is one of his. It fails closed for actions. A question that only asks him what he wants is
delivered unless the correction told the instance to stop asking. Standing orders cannot be passed this way. The judge can make mistakes; each pass is
recorded with his words (`supervisor/superseded.py`).

An instance can record an order heard from the operator with `record_order`. It cites the message file or
conversation ID. Up to 40 orders can be in force. The operator can drop an order directly or ask the
instance to drop or replace it in the web or app chat it is replying in (`drop_order`). The supervisor reads
the operator's displayed words from its chat store, excluding attached content, hidden and retried turns, and what
he wrote before the order existed. Lines he quoted are shown to the judge apart, as not his. A judge decides whether those words authorize the specific change. The tool fails closed on a refusal,
missing verdict or missing eligible conversation. Cycles, sleep, scheduled jobs, exams and trial replays cannot drop orders.
The judge interprets natural language and can make mistakes. Drops record the actor and request, and the
operator can restore an order by adding its text again.
Refusals are counted per rule. Only passing messages to the operator advance a held correction's pass
count, and only a refused operator message restarts it. Drafts, calendar changes and other messages do neither.

With `SHAFT_PUSH_HOLD=1`, the default, device notifications for non-urgent messages
wait through quiet hours and after the daily push budget is reached. The inbox still receives the message. Urgent messages and open
conversations bypass both holds. A reply within two hours bypasses quiet hours but keeps
the budget. Non-urgent updates on a topic with a recent immediate notification from the same instance wait for
the digest even when `SHAFT_PUSH_HOLD=0` (`supervisor/pushes.py`, `hold_until`).

For presence, the supervisor keeps only the last-use time of each paired Mac, with no app names or activity
history (`supervisor/presence.py`, `note`). Every instance can ask with `record(kind="presence")`. It returns
yes, no, or unknown and gives the age of the last known use when available. Yes means a paired Mac is reporting
and was used in the last five minutes. No means none qualify. A Mac that stops reporting because it is asleep,
off, or the app is closed counts as inactive. In normal operation, unknown means no Mac is paired or the web
service has just started and is still waiting for Macs to reconnect. Unreadable state also returns unknown.
Unpaired Macs never count. Presence wakes no instance and tracks no iPhone use.

Remote control counts as use by design. macOS can also count input generated by software. Another program or
assistant driving a Mac can make the operator appear present. The server sees only the idle time and cannot tell
what generated the input. SHAFT's browser tool acts inside the browser and sends no macOS input.

A wait (`wait_for`) widens no access. The watch checks the grants on every pass, a thread found because it is awaited
passes the same label check as `mail_read`, and a source whose grant is gone ends the wait. What arrives is marked as
written by its sender. A wait sends nothing to anyone.

An instance can arm `urgent_alert` only in the chat reply where the operator asks to hear at once about a specific
event. It cites the supervisor's copy of that reply's displayed words, with hidden, retried and quoted turns
handled as for `drop_order`. A judge must approve the event, phrases and expiry. A request to keep an eye on something
does not by itself authorize an alert. A changed conversation or missing verdict refuses the tool. There are at most
five alerts in force, expiring within 14 days.

A send using the alert id must be to the operator, while that alert is in force. A judge checks the outgoing text
against the event and previously sent texts. The supervisor rechecks the expiry, cancellation and send history under
lock before claiming it. A judge refusal prevents sending, and a missing verdict allows only ordinary urgency.
Ordinary urgency bypasses SHAFT's holds. Only a positive urgent-alert verdict can set Apple's Time Sensitive level.
A Focus may still hold the notification depending on device settings. Watches match only granted incoming content,
without a model. An instance can end an alert, and the operator can cancel it. A trial replay cannot use these tools
to change alert state or deliver Time Sensitive notifications. The judge interprets natural language and may make
mistakes.


## Filesystem reads and copies

The supervisor runs outside the sandbox, and an instance can put a
link anywhere in its own folder. Its safe filesystem helpers open files one folder at a time through descriptors, none followed if it is a link (`supervisor/core.py`:
`open_beneath`, `safe_read`, `safe_write`, `walk_beneath`, `copy_beneath`); a pipe in a file's place is refused,
never waited on. The policies below describe those helpers; they do not establish that every caller uses them.

- **What goes out** (an attachment, an image for `describe_image`, a file the coder reads, a judge's evidence):
  a link anywhere on the way is refused, even one that stays inside the folder. To that reader a link is no file.
- **Instance Files** (the web Files page and the native app's instance file route): both use
  `web._instance_file`, which applies the web Files exclusions and opens regular files through `open_beneath`.
- **A copy** (a battery exam's, a gate's scratch copy): a link that stays inside the copy, relative, its `..`
  first and no more of them than its folder is deep, is copied as the link it is, so the copy runs the code the
  instance runs; any other link is left out. The supervisor reads no link while copying; the copy's folders are
  made and its files created through descriptors (`O_EXCL`, `O_NOFOLLOW`), so a folder of the copy swapped for a
  link is refused, never written through.
- **Code** (`shaft/`, `tests/`, `plugins/`, `.python-version`, `requirements.txt`, as the gate sees them): a link
  is an entry of the gate's snapshot (its target, never what it points to), and so is anything else that is not a
  plain file of one name, a file with more than one name (a hard link), a pipe, a socket, a device. One added,
  removed or changed is a change, and a change with any of them in a code path fails the gate untested (the
  template has none). The gate's restore puts back each file as a new file renamed over whatever stands there, a
  link, a pipe, one name of a hard-linked file, never writing through it, makes a folder replaced by a link again
  through descriptors, and puts an approved file back where a link stood; every path it put back is read again, and
  if any is not as approved the run is refused ("run refused", an alert on the panel), so nothing runs on it.

Safe outgoing-file reads exclude keys, git and logs (`secrets/`, `.git`, `logs/`) by folder identity and name.
The helpers compare both folder identity (device and inode) and case-folded names, covering
alternate spellings on case-insensitive volumes. The sandbox also denies reads of `secrets/` (`supervisor/sandbox.py`). Reads are bounded: one file at `SHAFT_FILE_READ_MAX_MB`, the gate's code snapshot
at `SHAFT_SNAPSHOT_MAX_MB`, a copy at `SHAFT_COPY_MAX_GB`, any walk at `SHAFT_TREE_MAX_FILES` files and folders and
`SHAFT_TREE_MAX_DEPTH` deep. Past a bound the operation fails instead of returning a partial snapshot or copy. If a run's code grows
beyond the snapshot bound, settlement restores its starting files and config writes and writes a journal note.
New files remain uncommitted until the code is small enough to check. Pre-launch
code that is too large to compare refuses the run and can remain in place (`runner._too_big_to_check`,
`runner._settle`).

## Append-only journal

`supervisor/runner.py`, `enforce_journal`, checks for rewritten history and attempts to
restore the original journal while keeping the rewrite aside. A link or other non-file
entry is moved aside unread. An unsafe path or OS error is reported and can prevent
checking or restoration. Restoration is not guaranteed after such an error.

## Slow core

A core personality change, including removing the whole `## Core` section, sooner than
`SHAFT_CORE_MIN_HOURS` (default 72) after the last core change is reverted: the previous core is put back, with its
heading restored if it was renamed and a duplicate section removed. A first core, or a change from an empty core, is
kept and starts the clock. If the personality file cannot be written safely (a link in its place), the change stays
and the instance is told why. See `supervisor/runner.py`, `enforce_core`.

## Test gate

### Scope and test sources

`supervisor/gate.py`, `CODE_PATHS`, defines the gated code paths: `shaft/`, `tests/`, `plugins/`,
`.python-version`, and `requirements.txt`, plus config lines changed through `set_config`.
Memory and other non-code writes are not gated. If a run changes these code paths or config lines, the
invariant tests and plugin checks run; failure restores the old code and the config lines the instance
set, and tells the instance why. The supervisor's own tests run from its last commit (and the template's), in a
clean copy under `.supervisor/gate-tests/`, never from the checkout: an edit someone is still making there cannot
decide a verdict. They run in two parts: modules that read the instance (`test_invariants`, modules naming
`SHAFT_UNDER_TEST`, and their direct or indirect importers) at every gate; the rest ("shared") once per commit pair
while a pass is fresh. A module the scan cannot parse also runs at every gate. The shared pass is recorded beside
the tree under `.supervisor/gate-tests/<commits>/`, one file per key (commits, interpreter on disk, `SHAFT_*` settings
except `SHAFT_UNDER_TEST`), reused for up to a day. Only passes with tests run are recorded, never failures; a shared
run that fails or times out deletes that key's record. A lock allows one shared run per commit pair at a time; its wait
is bounded by the shared part's limit and fails closed. That limit is derived (`gate.shared_limit`): twice the 95th
percentile of the shared part's passing runs of the last 14 days that no other run of a part overlapped (the newest
20), never under `SHAFT_GATE_TIMEOUT_S`; with fewer than five such runs it is `SHAFT_GATE_TIMEOUT_S`, and the gate's
output says which. An instance's own tests have a limit derived the same way from their own runs (`gate.own_limit`).
Every run of a part, timed out ones included, is a row of `.supervisor/gate-parts.jsonl`. Each part passes only with exit 0 and its runner's successful
report carrying the token given on stdin. The shared part sets `SHAFT_UNDER_TEST` to an unreadable folder and blocks
instance-part modules from import, so reaching the instance through a route the split missed fails it. `load_tests`
hooks fail their part. A test that hides the variable's name AND skips when the folder is unreadable can escape this;
that residual case is accepted because supervisor tests are trusted committed code instances cannot edit. The
unpaused scheduler warms the shared part after each merge (`shaft gate warm`), refreshing passes older than half a
day on its hourly check. A warm-up test failure is one panel alert and is not retried on those commits during that scheduler run.
A timeout retries one hour after it ends (`supervisor/autonomy.py`, `warm_ended`).

### Failure classification and held changes

If sandbox infrastructure is unavailable, `gate.Output.refused` causes `runner._settle` to refuse settlement.
Code and config changes remain unsettled, without revert, holding, or probation, and must be checked before
a later launch. This is distinct from a failed check.

A failed gate is classified (`gate.Output`). The classification never lets a change through: it is reverted, or held
on the code unapproved (below).

| Failure class | Conditions |
|---|---|
| Baseline | Shared tests fail or time out; the gate itself errors; a protected copy fails for a reason other than size or invalid entries; or the supervisor's instance-part tests are the only failing check and fail again against approved code. |
| Candidate | Other failures, including instance-part tests that fail only with the change, plugin checks, instance tests, their timeouts, or a link in place of `.tmp`. |

A candidate failure wins over a baseline one. A shared part out of its limit does not stop the gate: the checks that
read the change still run. When that timeout is the only failure, the change's code files are **held on the code**
(`on_code`): not reverted, not approved, not committed; the held record keeps their base bytes too. A run starts from
them (`runner._reconcile` does not gate them), and the re-gate gates them where they stand: kept and committed, put
back to their base if a check of them fails, still held on the code if the clock runs out again, or taken off the code
and held as below if the baseline is red.

A gate also **gives way** to a reply to the operator that comes to wait for the instance (`gate.giving_way`,
`runner.waiting_replies`). Its shared part stops whatever the change. When the change is only `plugins/` and `tests/`,
which run in processes of their own, every check stops, the change is held on the code unchecked, and the reply starts;
the instance is told in its journal. The scheduler gates it again once the instance is idle, a minute after the last
attempt instead of an hour, and a re-gate that gives way spends no try. A later change made before that is judged together with it, as if one run
had made both. A change to `shaft/`, the environment files or
config lines keeps the reply waiting for the checks that read it, because the next reply runs on that code.

A held change whose files changed since is dropped as superseded: whatever the
code holds is gated like any change. A later run's passing gate, whose tree carries the held change, commits it with that run's
change; a settle that did not gate and commit it never records it as approved. A re-gate whose commit fails keeps it held. Config lines are never held on the code: a change that set any is reverted and
held as below. On any other baseline failure the change's code files are
also **held** under `.supervisor/gate-held/<name>/<id>/` (the bytes it wrote, each file's base digest, the
instance's commit, a patch to read; the instance cannot write there), and the instance is told in its inbox and
journal; config lines it set are undone and not held. After a green warm-up the scheduler starts `shaft gate regate`:
for each instance not busy or paused, under its run lock (never waiting), each held change is written back only if
every file it touched is still as it was when held, else dropped with a message carrying its patch, and settled
like any run's change, through the same gate: kept and committed, reverted and dropped if a check of it fails, or
held again if the baseline is red again, up to three tries. Every outcome is an inbox message. Every settled gate for an
instance's change is a row of `.supervisor/gate-runs/<name>.jsonl` (outcome, failing tests, the last
3,000 characters of a failed gate's output), which `record(kind="gate")` shows to that instance only, with its held
changes.

### Sandboxed checks

The plugin check and the instance's own tests run in its sandbox with no network at
all, like `run` without its proxy. A check that runs past its time counts as failed, and so do gate errors other than the infrastructure refusal described above. No unchecked change is approved.

### Process cleanup and settlement

The supervisor attempts settlement after a normal end, failure, timeout, Ctrl-C, or handled stop.
Sandbox infrastructure refusal can defer settlement as described above. The agent and its children run
in a process group of their own, ended with SIGTERM then SIGKILL before the gate looks; the same
holds for each `run` command, subject to the orphan discovery limit below. A process that left the group
(`setsid`) is found by its working folder: once its parent is gone, anything still working in the instance's
folder is ended too (your own shells there keep their parent and are spared). A battery exam's copy, a random
folder nobody else works in, is swept harder: every process working in it, everything below each, and each one's
ancestors while they share its session or process group (a parent that left the copy while its child stayed). One
that left the instance's folder is not found; the sandbox is the boundary then (it can write only the instance's folder and the folders shared with it for writing, and what it writes there
later is caught as below). A kept change is committed with exactly the bytes the gate checked, written into
git's object store and a separate index, never read again from the working tree, and if the file on disk differs
from them by then, it is put back to them (logged as FAILED, with a journal note); the approved-code record is
made from the same bytes.

### Protected code

The supervisor materializes the approved start-of-run
snapshot under `.supervisor/protected/<name>/<pid>-<random>/<name>/`. It copies exactly the code paths
`gate.snapshot` covers, from the bytes already read, within the snapshot's tree bounds and `SHAFT_COPY_MAX_GB`.
Code files are mode 444 and directories mode 555; the sandbox allows reading this copy and denies all writes
to it, including chmod and renames. The launched agent uses isolated Python with this copy first on its import
path, excluding the working directory. Its cwd and `SHAFT_ROOT` still point at its instance folder, where its
mind, notes and working edits remain writable. Broker `run` and plugin execution still use the working folder,
so a plugin written during a run can be tested before settlement. At settlement a separate protected copy of
the gate's snapshot supplies both the supervisor invariants and the sandboxed plugin and instance tests;
of the copy only its `.tmp/` is writable. The copy also holds `config.env` for the trusted tests that read it, and
reads the instance's Python environment in place. Both copies link every other top-level entry of the instance
folder back to it (`protected._link_data`), never a code path. Code that locates data relative to its own file can still read
that data through these links. The copy leads the import path, so an entry that could supply an
import, a module file (`unittest.py` would replace the gate's runner) or a folder with an `__init__`, is never
linked; a plain folder can only be a namespace portion, which never shadows a module. The gate's tests run in the
instance's own sandbox, as a launch does: they read and write its folder as in a launch, never its code
paths in either place nor its Python environment. The commit and approved-code record use the same snapshot bytes.
This closes both check-to-use windows: a working file changed after reconciliation cannot supply a launched
import, and a file swapped after the gate's snapshot cannot supply its tests. Copies are removed after the
run or gate, including on exceptions; copies left by dead supervisor processes are swept before making the
next copy for that instance. Quiet conversations retain their launch copy; trial replays and battery exams
retain their own copies. Code snapshot reads use the descriptor-based helpers in `supervisor/core.py`.
Stopping a service that starts runs (the API, the scheduler, a terminal
conversation) ends its runs' processes first.

### Approved baseline

After every settlement the supervisor records
the code it approved (`.supervisor/baselines/<name>.json`: the last commit, plus what the gate passed that git
does not hold, an ignored or untracked file in a code path), where the instance cannot write. Before any run,
whatever is not the approved code (an earlier run that ended before it was checked, a file edited from outside)
is gated first: kept, or put back as approved, the rejected files copied to `.supervisor/rejected/<name>-<time>/`
and named in the instance's journal and the log. A merge, rebase, cherry-pick or revert in progress in the
instance's worktree, or code that cannot be compared, refuses the run instead ("run refused" in
`.supervisor/supervisor.log`, an alert on the panel): finish or abort the merge and the next run checks it. Until an
instance's first settlement under this scheme, its last commit is the approved code. An edit of yours to
`config.env` is never reverted or credited to the
instance: it is committed on its own ("config.env changed from outside the instance"); so is an edit of yours to
`drive.md` ("drive.md changed by the operator"), with a note in the instance's journal that its drive changed.

## Trials

With the `trial` tool, an instance can test a change to its own
code or prompts before keeping it. The supervisor runs the gate on it, rebuilds N (default 6) of its past
autonomous cycles from saved state (its branch at that moment, the inbox it read), and runs each twice, once with
current code and once with proposed code, in scratch copies under the same sandbox, through a replay broker that
sends nothing (messages, writes, keys are checked and recorded, not carried out; web reads are real and
shared by both runs; the replay's own network is refused and traced; no coder). A judge not told which run is which compares each pair, effectiveness first,
in both orders; a sign test (α 0.1) gives better / worse / no clear difference, sent to the instance's inbox.
Nothing is applied: the instance adopts the change itself, and if it makes the trialled edit (the same lines
removed and added, even if the rest of the file moved on) its probation knows the verdict. On the local model a trial uses only idle time (no run, conversation, wake or
sleep due within 15 min; cut off 90 s before one) and otherwise runs on `SHAFT_TRIAL_FALLBACK_MODEL`
(mimo; `none` keeps it waiting for the local model); at once for an instance waking more often than every 30 min, else after `SHAFT_TRIAL_LOCAL_WAIT_H`
(6) or two preemptions. Caps per instance per day: `SHAFT_TRIALS_PER_DAY` (2), `SHAFT_TRIAL_DAILY_USD` (3),
`SHAFT_TRIAL_LOCAL_UNITS_PER_DAY` (24); `SHAFT_TRIAL_N_MAX` (10). Ledger: `.supervisor/trial_usage.jsonl`;
trials: `.supervisor/trials/<name>/<id>/`.

### Replay records

`ReplayBroker` in `supervisor/broker.py` validates and answers `record_order` as a live call.
`drop_order` is refused in a replay. Recorded orders and outgoing-check results stay in the replay and are visible to later calls in that replay.
A replayed `nothing_to_do` answers as a live call and leaves only a trace entry.

## Probation

A kept self-change is undone if the achieved difficulty per cycle (success ×
judged difficulty) over the next `SHAFT_PROBATION_CYCLES` (6) cycles *that used it* (a plugin only
when the cycle called it; tests never) falls clearly (0.15 on a 0 to 1 scale) below the level before
it, and a permutation test says chance alone gives such a drop under 5% of the time. Undoing
restores exactly the change's files from git (as they were before it) and commits that as the
supervisor; memory, journal and self are never touched. A restore that cannot be done (a file was
changed again since, or the tests fail with the earlier version) stays on probation and is logged.
A change adopted against a trial's 'worse' verdict is undone on any drop, without the chance test.

## Judge

One autonomous cycle in `SHAFT_JUDGE_EVERY` (default 2, drawn after the run, so the instance cannot
tell which) is graded from its tool log by a cloud model picked at random from a rotation (`SHAFT_JUDGE_MODELS`,
default MiMo and GLM 5.3 Flash), never the model the judged instance runs on; each verdict
records its judge, and a cycle left out has no verdict rather than a failing one. A cycle that sends the operator
a message, mail or document (or claims to, in finish_cycle's `delivered_via`) is always graded; one the draw left out
is marked `operator_selected` and kept out of the sampled grade aggregates, so they stay a random sample. The second judge's model
(`SHAFT_JUDGE2_MODEL`, DeepSeek V4.1 Flash) stays out of the main rotation, so its cross-check is independent; a
pool that still lists it uses it only when no other judge may grade, and that cycle gets no second judgment. Every
judge call goes through `supervisor/modelcall.py`: Claude models straight to the Claude API; OpenRouter ones under the
instances' data policy (no data collection, zero retention); `custom/` ones to the operator's endpoint at their declared
prices; `codex/` ones to a ChatGPT plan, through a short-lived Codex app-server of the supervisor's own. A pool of one
model that is the instance's own (an operator whose one provider offers one model) grades it with that model, and the
verdict records `"independence": "same-model"`; a pool of several models never does. A trial pair keeps
one judge for both orders; a battery item one grader for both arms, and a battery era is the whole pool. Results
feed `self/stats.md`.

### Autonomous work filing

The model selected by `SHAFT_WORK_MODEL` receives recent work titles and changes, a cycle's goal, success
criterion, origin, outcome, unfinished tasks, written document paths and up to 600 characters from each delivered
operator message in its run. A promise gives its text, due time and criterion. A live classification receives
its goal and recent works. `recap.redact` removes known secret patterns before sending this data through
`modelcall.ask`. The model's output groups records and describes changes. Message logs and served call fingerprints
supply the delivery facts. Set `SHAFT_WORK_MODEL=none` to turn the model calls off.

### Messages a page proposed

A message an artifact's page proposed and the operator sent (`supervisor/page_message.py`) is a request, never his own
words, since a page can hold text from the web. A reply to it opens none of his browser tabs, sends no Google Chat
draft and records no standing order; what a page wrote is left out wherever his words are looked for
(`superseded.is_his`). It has a reply of its own: nothing he wrote before stands beside it, and what he writes meanwhile
waits for the next reply. The app shows the exact
text outside the page before anything is sent, and only his Send delivers it.

### Conversation order checks

`supervisor/unrecorded.py` sends the judge the last `TRANSCRIPT_CHARS=24000` characters of an ended,
written-up conversation, including agent and operator turns, plus that conversation's recorded commitment
promises and due times and standing-order texts sourced to it. Open conversations are excluded.
Returned quotes must match visible operator turns, outside their quote-reply lines (words found only there are the
instance's own, quoted back, and are not counted as orders). The check runs in `metrics.after_cycle`, with
`PER_RUN=3` judge calls at most. A start marker is written even when the judge is down or nothing is pending.
Write-ups more than `FIRST_RUN_HOURS=24` hours before that marker are skipped.
It never writes commitments or standing orders: an unrecorded order reaches the instance as an inbox note from
"supervisor (unrecorded orders)", which it records or ignores. Trial replays never run it.

## Git

After every run the instance's mind is committed to its mind store and its skills and kept
code to its branch, with the same message (author `SHAFT/<name>`). The branch git calls use the main
repo's worktree registry with hooks off; the mind store's run with hooks, fsmonitor, the user's git
config and the instance's own `.gitattributes` off, and add with `-f` (its `.gitignore` files cannot hide
part of its mind); so an instance cannot redirect the supervisor's git calls. A mind path is never
staged on the branch. Trial replays read the mind as of the replayed cycle's start from the store.

## Budgets

Only one run per instance runs at a time. A cycle is stopped after
`SHAFT_CYCLE_TIMEOUT_S` (2400 s), a sleep after `SHAFT_SLEEP_TIMEOUT_S` (5400 s). Runs receive
their deadline and a request to wrap up before it; a stopped run leaves a journal note. A cycle and a sleep
also see their *operational envelope* before they hit a limit: calls left this run, minutes left, today's
cloud, coder and trial allowances, any probation window (cycles used / needed) and the next sleep, computed by
the supervisor (the broker's `GET /envelope`, not a tool and not counted), shown in the first prompt and, calls
and minutes, after every step. It carries no keys and no host paths. Live and replay envelopes use `calls_used`, `calls_max`, `run_usd`, `cloud`, `consult`,
`coder`, `trials`, `probation`, `next_sleep`, `next_wake`, and `pushes`, with no replay flag.
Unavailable fields can be null. Consultations are unavailable in replays. Spend, trial starts and probation counts stop before the replayed cycle's start; the schedule is computed
from that start. Closed probation entries cannot be reconstructed.

## Your conversation comes first

`shaft talk` asks other instances' running cycles to wrap
up at their next turn when they use the same local model server (an instance on a cloud model shares
nothing and is left alone, in either direction). An instance's running cycle is paused only while a reply
to you is being written (terminal, API or Telegram) and resumes as soon as it is done, even with the
conversation still open; an open but quiet conversation does not stop its cycles from starting. A conversation holds its instance only while it replies, so you can chat in the terminal and
through the API at the same time. Open conversations are never written up early; a conversation
picked up again after its write-up gets a further entry. Ctrl-C in a conversation ends it cleanly
(the instance still writes its journal entry).

## Failure reporting

A run that ends in an error leaves a journal note with what it printed
last; a nightly sleep skipped because the instance is paused is noted too. Every instance's context
says when it last slept and what came of it, even after the entry scrolled out of its recent journal.

## Updates

The supported path for template fixes is `shaft update`, under its run lock
and the test gate; never mid-run. A merge whose only failing check is the instance's own tests is kept when every one
of those tests fails the same way (the same exception and message) on its code before the merge (a protected copy of it): such a test reads the
instance's live data, not the merged code. The instance is told in its journal. Any other failure rolls the merge back.

## Scope of these controls

These are code-enforced restrictions, not a claim that arbitrary self-written code is
safe. The sandbox has explicit local service exceptions; the public egress proxy
itself rejects all non-public destination addresses. Data an instance can read may
be sent to public services. Provider routing requests are not an independent audit
of a provider's retention practices. See [SECURITY.md](../SECURITY.md).

The instance cloud cap does not cover all supervisor spending. Coding, consultations, and trials have separate allowances. Cloud and trial admission
checks use recorded usage; an admitted request can finish above its remaining allowance.
Consultations reserve an estimated worst-case cost, but a provider can report a higher cost.
Judging has an alert threshold, not a hard cap.
Sources: [cloud cap](../supervisor/cloudllm.py),
[coder cap](../supervisor/coder.py), [trial cap](../supervisor/trial.py),
[judge alert](../supervisor/panel.py).

| Rule | Implementation |
|---|---|
| Filesystem, local ports, clean environment | [supervisor/sandbox.py](../supervisor/sandbox.py), [runner.py](../supervisor/runner.py) |
| Public egress addresses | [supervisor/egress.py](../supervisor/egress.py) |
| Instance Python | [supervisor/pyenv.py](../supervisor/pyenv.py) |
| Broker tools and quotas | [supervisor/broker.py](../supervisor/broker.py) |
| Journal and personality | [supervisor/runner.py](../supervisor/runner.py), [metrics.py](../supervisor/metrics.py) |
| Gate and config restoration | [supervisor/gate.py](../supervisor/gate.py) |
| Trial replay and comparison | [supervisor/trial.py](../supervisor/trial.py) |
| Probation | [supervisor/metrics.py](../supervisor/metrics.py) |
| Judge rotation | [supervisor/judge.py](../supervisor/judge.py) |
| Private mind commits and guards | [supervisor/mind.py](../supervisor/mind.py) |
| Run deadlines and conversation priority | [supervisor/runner.py](../supervisor/runner.py) |
| Template updates | [supervisor/__main__.py](../supervisor/__main__.py) |

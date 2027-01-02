# Security

SHAFT runs LLM agents that write and execute their own code. Treat that code, and everything the agents read, as
untrusted. This page states what the supervisor protects, what it does not, and how to report a problem. The full list
of enforced rules is in [docs/safety.md](docs/safety.md).

## Threat model in one paragraph

The supervisor assumes an instance may be wrong, manipulated by what it reads (prompt injection), or actively trying
to escape its rules. It keeps the instance away from your credentials, your files outside its own folder, your local
network and the supervisor's code. It does not stop an instance from sending what it has read to the public internet,
from acting within the access you granted it, or from spending money up to the checks described below. Granting access
is granting it to the instance and to anyone who can put text in front of it.

## What the supervisor protects

| Boundary | How | Limits |
|---|---|---|
| Filesystem | Each run executes under macOS `sandbox-exec` (`supervisor/sandbox.py`). Writes are limited to the instance's own folder (minus `secrets/`, `config.env`, `drive.md` and `shaft-docs/`), permitted devices and the image tools' temporary files; the broker's `run` tool may write less. Each shared folder appears as `shared/<label>/` and is read-only unless the operator allows writing in that folder, and only there ([shared folders](docs/safety.md#shared-folders)). An instance can have multiple shares. On a Mac-app install, `~/SHAFT/.runtime/bin` and `~/SHAFT/.runtime/python` are read-only too: the uv and Python 3.12 the app installed, which the instance's agent, plugins and tests run on (`sandbox._runtime_reads`; never uv's cache, never a write; only real folders inside an unlinked `.runtime` — a link there gets no rule and its runtime is not used, `core.runtime_dir`). Your home folder, `/private/tmp`, `/Users/Shared`, `/Volumes` and the per-user temp and cache folder are closed; if macOS does not say where that per-user folder is, the run refuses to start. | `sandbox-exec` is a containment layer, not a virtual machine, and Apple marks it deprecated. |
| Supervisor code and state | Instances cannot write `supervisor/`, `.supervisor/`, their `config.env` or `drive.md`. Each live run imports its `shaft` package from a read-only copy of its last approved code. | Plugins and the broker's `run` tool execute the writable working tree; what they changed is gated when the run settles. |
| Self-changes | Changes to the instance's code paths (`shaft/`, `tests/`, `plugins/`, `.python-version`, `requirements.txt`) and the config lines it set through the broker must pass the test gate. A failed check reverts them. | If the gate cannot run at all (its sandbox cannot be built), nothing is reverted: the change stays unsettled and the run is refused until a later gate settles it. Memory, notes and other non-code files are not gated. |
| Journal and core | The journal must stay append-only: a rewrite is replaced by the previous text. Once a core personality exists, another core change within 72 hours is put back. | If `memory/` is a link or a write fails, the supervisor records a note instead of restoring. A first core, or a change from an empty core, is kept. |
| Credentials | The supervisor reads the root `.env`. The broker attaches keys to the requests it makes; the sandbox passes on only an allow-list of environment variables and denies the instance's secret store. | These controls protect configured credentials. They cannot stop you from pasting a secret into a message or a readable file. |
| Local network | The egress proxy (`supervisor/egress.py`) and the broker's `fetch_page` and `http_request` refuse non-public addresses (localhost, LAN, link-local, tailnet), check the address for every connection and redirect, and connect to the address they checked. The sandbox opens only the supervisor's own local ports. | One opt-in exception: `SHAFT_TAILNET_GRANTS` lets one instance's keyed `http_request` reach named tailnet `host:port` pairs. The granted service sees whatever that key may do there. |
| Other processes | The sandbox refuses an instance the arguments, environment and memory of every process outside it (`sandbox._other_processes_closed`). SHAFT hands credentials to the programs it starts through a pipe or a private file, not in their arguments. | The rules cover the ways we know, measured on macOS 27, and use undocumented macOS behaviour. `supervisor/tests/test_sandbox_processes.py` checks them on the Mac that runs the gate, and they may need another look after a macOS update. Programs you run outside SHAFT are still open to each other. |
| Leftover processes | When a run ends, the supervisor ends its process group and any orphan still working in the instance's folder before it settles the run. | A process that starts its own session and leaves that folder is not found; only the sandbox limits it. |

**Contacts.** Pairing is available to the operator through the paired app. The supervisor keeps contact keys and labels
in its private Contacts store. Mailbox connections use HTTPS to checked public addresses with certificate verification
and no redirects. A mailbox can observe connection metadata and refuse or delay requests. The operators establish peer
identity by comparing the code. See the [Contacts protocol](relay/PROTOCOL.md).

The tool-free Contacts reader's provider sees the enabled topics' notes and shared document copies, plus exchanged
messages. The reader sees an earlier reader reply only while its original topic is on and has the same name, even if the
operator approved it. The server checks the draft's contact revision after the mailbox answers, before the sealed reply
enters the outbox. A reply shown as **Sending** that is already sealed cannot be recalled. A hostile contact can draw out
an entire shared document or produce a deceptive draft. Follow shares
later versions, including what the instance writes there. Passing an incoming message puts hostile text within
the instance's reach. The inbox labels it as an outsider's words with no authority, and the instance may still act on it.

## What it does not protect

- **The public internet is open.** An instance can send anything it has read to any public address, and can act on
  public services with keys you gave it.
- **Prompt injection.** Mail, calendar events, Drive files, Google Chat messages, meeting transcripts, shared folders,
  Shortcuts output, Claude notes, and web pages can carry instructions. An instance acting on them uses the
  authority you granted.
- **Spending.** Per-instance daily checks exist for the cloud model (`SHAFT_CLOUD_DAILY_USD`), coding hand-offs
  (`SHAFT_CODER_DAILY_USD`), consultations and the instance's own trials. Each is compared with recorded spending
  before work starts, so one admitted task can exceed it. Judging has an alert threshold, not a cap.
- **What an instance remembers.** Revoking access removes the grant and downloaded copies, not what the instance
  wrote down or copied elsewhere.

## Access you can grant

All Google credentials stay with the supervisor; the broker checks the grant on every call.

- **Operator Gmail:** reads are limited to threads carrying a label you granted, or to the whole mailbox when you
  grant it (`*`; drafts, trash and spam are still never shown). The OAuth scope itself is not
  label-limited; the supervisor checks the grant on every thread it returns, reads or downloads from. A draft grant
  on a label also lets an instance leave drafts in that account (a reply in a thread it can read, or a new message),
  never send them: you press Send, on the draft's card in the chat or in Gmail. Gmail has no drafts-only scope, so the
  `gmail.compose` token the supervisor holds can send. One call does, for one existing draft, when you press Send on its
  card; no broker tool reaches it, and a test fails if one ever does. The card sends only what it shows. An
  instance can update only a draft it created and you have not edited since; it has no delete. It can put on its
  draft a label you granted it for drafts on that account, which needs `gmail.modify` on the supervisor's token: that
  scope could trash or relabel any message, and the only such call in the code changes labels on a draft the
  instance wrote (a test fails on any other). The supervisor's one door to Google also refuses every Gmail write on your
  accounts except a draft upload, that label change and that one send, before a request exists, so a send from your address
  cannot leave it whatever a tool asks. An instance sends mail only from its own account. A labelled draft you send is mail under that label. A draft can carry
  what a hostile email asked for: read its recipients and attachments before you send it.
- **Operator calendars:** read access per calendar. Write grants let an instance create and move events. A change that
  involves other attendees, and every reply to an invitation, becomes a proposal that waits for your approval. For
  instances with ask-first on, an action the operator marks as over-reach also demotes that class of action to
  approval-only or refused until you restore it.
- **Operator Drive:** Drive read grants are per account. The supervisor holds a whole-Drive read token. `own` reach covers files
  the account owns, its Shared Drives, and same-domain files only when Drive reports that the account can create
  Shared Drives. `--all` adds external shares. Content an instance reads goes to whichever model serves that call;
  with a cloud model, it leaves your Mac. The operator's Google Slides and Google Docs exports use `drive.file`
  and the Drive create endpoint. The operator account's Google session refuses Drive API updates, deletion and
  permission changes. The broker exposes no export tool.
- **Operator Google Docs:** `drive.file` also covers files SHAFT made and documents chosen in Google's picker.
  A per-document grant lets the instance read and propose text changes. Only the operator's **Apply** on the
  card can write through the Docs API. The supervisor checks the grant and the displayed paragraphs again.
  Google must accept the exact revision the supervisor just read. See [Google Docs grants](docs/safety.md#google-docs-grants).
- **Operator Google Chat:** read-only per account, covering every conversation with no hide list. Every call checks
  the grant; messages and watch deliveries name their senders and mark their instructions as not the operator's.
  Colleagues' messages reach model providers and can carry injected instructions. Revoke deletes downloaded copies
  under `gchat/`, but memories remain. A Workspace admin can see and block the OAuth client. See the
  [four accepted risks](docs/integrations.md#the-chat-risks-you-accept).
- **Operator Signal and WhatsApp:** read-only, per conversation or per app. The supervisor reads the desktop apps'
  archives on its Mac through the SHAFT app, which needs Full Disk Access and Signal's Keychain item. Any program running
  as you could start the app's reader; an instance's sandbox stops it. Other people's private messages reach model
  providers and can carry injected instructions. Revoke deletes downloaded copies under `messenger/`, but memories
  remain. See the [accepted risks](docs/integrations.md#the-signal-and-whatsapp-risks-you-accept).
- **Meeting recordings and voiceprints:** The supervisor stores audio and voiceprints on its Mac. The paired
  app can request an audio clip for speaker review. Instances receive only text under a meeting grant, and each
  transcript page identifies the participants as its speakers. Transcript text can reach the instance's model.
  Only the operator can confirm a speaker name and enrol a voiceprint. [Meeting access](docs/meetings.md#instance-access)
- **Operator Shortcuts.** Grant shortcuts one at a time with `shaft shortcuts`. Each runs on the server Mac as the
  operator, outside the instance sandbox, with the Shortcuts app's permissions. SHAFT cannot inspect what it does.
  Trial replays cannot run granted shortcuts. With ask-first on, the operator approves the shortcut and its input
  on a card. The instance redeems that approval once. The broker checks the grant and any input file digest again.
  [Shortcuts risks](docs/integrations.md#the-shortcuts-risks-you-accept).
- **Commands on another Mac.** Only the paired SHAFT app on that Mac turns on or widens grants, per instance.
  The supervisor signs each request and the app checks it against its current poll and local grant. Commands run
  as the operator, outside the instance sandbox, and can reach that user's files. The supervisor's own Mac is
  excluded. See [Commands on another Mac](docs/integrations.md#commands-on-another-mac).
- **Notes from Claude.** Enable per instance with `shaft claude-notes`. `shaft mcp serve` runs over standard input
  and output as the operator. It accepts notes only for granted instances and exposes no conversation or memory
  content. The supervisor marks each note as coming from Claude and scrubs known secrets before delivery.
- **Reminders.** Enable per instance with `shaft reminders`. An instance can create, update, complete, and cancel
  its reminders, up to 5 creations per run and 50 active per instance. Only the operator can complete or cancel
  reminders the operator created.
- **Apple Reminders.** The signed SHAFT app reads and edits lists on the server's Mac. Grants are per list or all
  lists, off by default. The broker checks every call and the reader checks the grants on writes. Shared list text
  can contain hostile instructions. Other people in a shared list see changes and deletions.
  With ask-first on, the operator approves the list and item titles on a card. The broker checks the item records
  before asking the signed reader to delete them.
  [Apple Reminders](docs/integrations.md#apple-reminders-shaft-apple-reminders).
- **Instance-owned Google accounts:** an account you create for the instance. Its Gmail access can read, send, label
  and trash mail; its Drive access covers the account's files and files shared with it, including sharing, trashing
  and permanent deletion. This is far broader than the operator grants. The broker refuses a key for an account
  registered as yours.
- **Native push:** the APNs signing key stays at `.supervisor/web/apns/AuthKey_<KEY_ID>.p8`, outside every sandbox;
  keep it at mode 600 (the supervisor forces that mode on `apns.json`, not on the key). A push carries no message
  body: only the title, instance name, badge, sound and thread; the app fetches the text over the tailnet.

## Network access to the supervisor

The web UI, the chat API and the native apps' API bind to localhost and are reached through Tailscale Serve, on your
tailnet only, with one exception for the Mac app on the same Mac (below). Do not expose them through a public proxy
or Tailscale Funnel.

- The chat API (`/v1`) needs a bearer key and an allowed Tailscale login. The inbox endpoint is the exception: it
  accepts the narrower `SHAFT_INBOX_KEY` alone, without the login check, so anyone on your tailnet who holds that key
  can deliver a message and wake an instance.
- Web UI pages need an allowed login, the expected host, and a paired browser cookie; their form posts check origin and
  a CSRF token.
- The native apps' API (`/app/v1`) needs the same login and host and a paired device's bearer token. It reads no
  cookie, and the web pages accept no bearer, so a browser can never send an app credential on its own.
  `shaft web unpair` revokes a device.
- An instance's artifacts (interactive pages it writes under `notes/artifacts/`) are its own code, which may come
  from what it read on the web. They run with nothing of yours: the web UI serves each with its own
  Content-Security-Policy, `sandbox allow-scripts allow-downloads` (an opaque origin with no cookie or storage; a
  download link, such as an Excel export, saves a file when you click it; one naming a web address is fetched by the
  browser, as a link the frame follows already is) and `default-src
  'none'` (nothing loaded), served only as a frame of the web UI (opened on its own it is refused); the apps load it
  as a string in a web view with no persistent storage, a rule list that blocks every load and handlers for selection
  and page state (below). The web view has no bearer, and the apps open a link only after you confirm the address.
  A page can still follow a
  link inside its own frame, so it can show you another site there; what it holds is its instance's, which the
  instance could send anywhere itself.

  [Slide decks](docs/decks.md) filter instance markup and CSS. Their sandbox also allows modals, and their policy
  permits only the supervisor runtime script by hash.

  On interactive pages, the supervisor also adds `artifacts.SELECTION_JS`. It reports the text you
  select there, and up to 32 characters around it, to the page around the frame (`postMessage`) or to the apps' handler,
  so you can comment on that text. It sends nothing else and receives nothing; the web UI takes such a report only from
  one of its artifact frames, and both check only its shape (three strings within a comment anchor's limits). The
  page's own code can send the same report, so at most it can propose a quote, which you see in the comment before
  sending it.

  The apps add a Copy code button in an isolated WebKit content world. Only that world's main frame can call the
  clipboard handler. The button requires a trusted click and consumes it before the artifact's gesture handler.

  It also adds `artifacts.STATE_JS`, `SHAFT.state`: a page asks the web UI's frame parent or the apps' `shaftState`
  handler to read or keep one JSON object (at most 256 keys, 256 KB). The page never names which artifact it is: the
  host that shows it adds that, so a page reads and writes its own `state.json` and nothing else, and it still loads
  and sends nothing. The state is the instance's to read, as everything the page shows already is.

### The loopback path for the Mac app

Off by default. `shaft web on --local`, which the Mac app's installer runs, sets `SHAFT_WEB_LOCAL=on`; the Mac app on
the same Mac then reaches `/app/v1` at `http://127.0.0.1:8785` without Tailscale. Only `/app/v1` takes this path: the
web UI pages keep every tailnet check, and answer no one until `shaft web on` records a tailnet name.

- **Who can use it.** A request whose `Host` is `127.0.0.1` or `localhost` at the web port. The tailnet login and host
  checks are skipped. The paired device's bearer authenticates API calls. `GET /app/v1/local` reports the server's
  local identity without a bearer. A paired device is
  made by `shaft web pair --local`, which prints its secret once and needs the login `operator@local` that `shaft api
  on --local` adds. A pairing link is refused on loopback (`403 local_pair`).
- **Who it acts as.** The identity comes from the paired device's record in `.supervisor/web/devices.json`, never from
  a header: any local process could send `Tailscale-User-Login` to 127.0.0.1. A device unpaired since is refused.
- **Proxied requests take the tailnet path.** `tailscale serve` forwards whatever `Host` it was given, so a request
  carrying any header its proxy adds (`X-Forwarded-For`, `Forwarded`, `X-Forwarded-Host`, `Tailscale-User-Login`,
  `Tailscale-User-Name`) must pass the login, host and bearer checks as before.
- **What it adds.** No reach from other machines: the service still listens on 127.0.0.1 only, and instance runs
  cannot reach its port. A process running as you that holds a paired bearer can do what the app can, as it could
  with a browser's cookie.
- **The setup routes.** The wizard's `/app/v1/setup/*` routes run the CLI verbs a terminal would, as the paired device,
  so every verb's own checks apply. `POST /app/v1/setup/secret` writes only an allowlist of provider and tool keys
  (`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `SCRAPEBADGER_API_KEY`, `SHAFT_CUSTOM_API_KEY`, `HF_TOKEN`): the server's own keys
  and logins, Google clients and Telegram tokens cannot be written there. `CLAUDE_CODE_OAUTH_TOKEN` is written only by
  the sign-in below or by `shaft secrets set` in the terminal. A key or token travels on the verb's stdin,
  never in its arguments, a log line or an answer. SHAFT sends the stored Claude token to Claude Code through
  an inherited pipe. Only the pipe's descriptor number appears in the child environment. The Google client's JSON
  goes on the stdin of `shaft google client`,
  which the app runs as a local process.
- **Claude plan sign-in.** Starting or renewing Claude sign-in through
  [the app API](docs/app-api.md#31-claude-plan-sign-in) requires a paired bearer on loopback. iPhone, iPad
  and other Macs can read the sign-in state and estimated expiry. The server tests the token with one tool-free plan
  turn before replacing `CLAUDE_CODE_OAUTH_TOKEN` and recording its save date. It clears the Claude outage
  through the provider recovery path. The app receives the authorize URL and can submit a one-time code.
  The token stays on the server.
- **One restart barrier.** A restart of a running api, web or telegram service (`shaft api on`, `shaft api restart`,
  `shaft web on`, the app's API restart) holds `.supervisor/restarting.lock` and restarts nothing while an instance is
  replying in a conversation; `--force` skips that check, never the lock. A conversation that is open but quiet is not
  held: its next message reaches the restarted service. An api restart is also refused while a run is using the API (`--force` skips both checks; the app's route has no force).
  `shaft deploy` holds the same lock and restarts nothing while any conversation is open. A conversation that tries to
  open meanwhile is refused with "the server is restarting, try again in a moment". The app's restart routes and the
  web panel's share one lock per service, so two restarts of the same service never overlap.
- **The Mac app runs outside the App Sandbox.** Its setup runs `git`, `uv` and the server's CLI and writes `~/SHAFT`,
  which the App Sandbox forbids. It keeps the hardened runtime, and its notification extension stays sandboxed. It
  allows plain `http` to local addresses only (`NSAllowsLocalNetworking`), which it uses for 127.0.0.1. The iPhone and
  iPad apps reach the server over the tailnet only.

## Supported versions

Only the latest release tag on `main` is supported. Fixes are not backported.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: **Security → Report a vulnerability** on this repository. Include the
affected tag or commit, reproduction steps, expected and observed behaviour, and the boundary involved (from the table
above). Do not include real credentials or private instance data, and do not open a public issue with exploit details.

This is a one-person project. Reports are read and fixed as time allows; there is no response-time commitment.

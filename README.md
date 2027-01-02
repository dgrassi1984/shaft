# SHAFT

Persistent, self-modifying AI agents that live on your Mac. Each agent keeps its own memory, sets its own goals,
rewrites its own code, and talks with you. A supervisor that the agents cannot change runs them in macOS sandboxes,
holds every credential, tests each change they make to themselves, and has other models grade their work from what they
actually did, not from what they say they did.

SHAFT is a research project about one question: can an agent improve itself over weeks of unattended work without
breaking its own rails? Everything it does is recorded so you can check.

By Daniele Grassi. [MIT licensed](LICENSE).

## Status

- **Personal research project.** Interfaces, defaults and model dependencies change often; the [release tags](https://github.com/dgrassi1984/shaft/tags) say what changed.
- **macOS only.** It relies on `sandbox-exec`, `launchd` and, for local models, Apple Silicon.
- **Expect breakage.** Start with one agent, talk to it, run a few cycles by hand, and read what it did before you let
  it run on its own.
- **A clone gives you SHAFT, not anyone's agents.** GitHub holds the supervisor (`main`) and the starting agent code
  (`template`). Agents you create exist only on your Mac.

> [!WARNING]
> Agents run code they wrote themselves and can reach the public internet. Anything you let an agent read (shared folders, Gmail labels or whole
> mailboxes, calendars, Drive files, Google Chat messages, meeting transcripts, or Shortcuts output) can leave
> your Mac, including through instructions hidden in that material. Cloud calls cost money, and the spending caps are checks made before work starts, not billing limits. Read
> [SECURITY.md](SECURITY.md) before you grant any access.

## How it works

```mermaid
flowchart LR
    S[Scheduler] -->|wake| R[Run in macOS sandbox]
    R <-->|tools, model calls<br/>per-run token| B[Broker<br/>holds credentials and budgets]
    R --> G{Test gate<br/>if code changed}
    G -->|pass| C[Commit code to the instance branch<br/>commit mind to its private store]
    G -->|a check fails| V[Revert the change]
    C --> J[Cloud judge grades the tool log]
    J --> P[Probation: revert a kept change<br/>if later work gets worse]
```

1. The **scheduler** wakes each agent on its interval (every 2 hours by default, sooner for a message or a promise
   that falls due) and runs its **sleep** once a day from 04:00, when it consolidates memory, personality and goals.
2. In a **cycle**, the agent declares a goal, a success criterion and predictions, then works through tools. It runs
   under `sandbox-exec`. Every tool call and model call goes through the **broker**, which holds the API keys and
   enforces per-run limits. The agent never sees a key.
3. When the run ends, the supervisor checks the agent's journal and core personality. If the agent changed its code,
   plugins or configuration, the **test gate** runs the supervisor's invariant tests and the agent's own tests. A
   failed check reverts the change.
4. Code is committed to the agent's git branch. Memory, notes and self-description go to a separate, local-only **mind
   store**, kept out of the code branches.
5. **Cloud judges** (models other than the agent's own) grade sampled cycles from the recorded tool log. A kept change
   stays on **probation** for its next judged cycles and is reverted if the work gets worse.

The [architecture](docs/architecture.md) covers the layout, the evaluation design and why code and memory are kept
apart. The rules the supervisor enforces are in [safety](docs/safety.md).

## Concepts

| Term | Meaning |
|---|---|
| Instance | One agent: a branch `instance/<name>`, a worktree `instances/<name>/`, and a private mind store. |
| Template | The starting agent code on the `template` branch. New instances are made from it; `shaft update` merges later fixes. |
| Supervisor | The trusted side (`supervisor/`, Python standard library): scheduling, sandbox, broker, gate, judges, services. |
| Broker | A per-run local server that gives the instance its tools and model calls and keeps credentials out of its reach. |
| Cycle, sleep | An autonomous work session; the daily consolidation run. |
| Mind store | A local git repository with no remote that versions an instance's memory, notes and self-description. |
| Drive | `drive.md`: what the instance is for, in the operator's words. Only the operator changes it. Not Google Drive. |
| Test gate | The tests a self-change must pass before it is kept. |
| Judge | A different model that grades a cycle from the tool log, separately from the instance's own report. |
| Probation | The judged cycles after a kept change during which a decline reverts it. |
| Trial | A replay of past cycles with and without a proposed change, judged blind, before the instance adopts it. |
| Battery | A periodic set of held-out tasks, run against a blank copy of the template on the same model as a control. |
| Consult | An instance asking another model for a second opinion, under its own daily budget. |

## Requirements

- macOS with `sandbox-exec` and a logged-in user session (the services are `launchd` agents). The Mac app needs macOS
  26 or later and installs everything else it needs (below).
- One model provider. The Mac app offers three: an OpenRouter API key, a ChatGPT plan through Codex
  (ChatGPT for Mac or the Codex CLI), or an OpenAI-compatible endpoint whose prices you know. The terminal path below
  uses an Anthropic and an OpenRouter key; `bin/shaft provider` switches to the others.

For the terminal path:

- Python 3.12 or later as `python3`, git, and `uv` on your PATH (`brew install python@3.12 uv`). The scheduler, API,
  web and Telegram services record the absolute path of the Python that installed them; the model and embedding
  services run `.venv-bonsai`'s Python. If either moves, run that service's `on` command again.
- Git `user.name` and `user.email` set: creating an instance makes commits.
- For the [cloud-only quickstart](#quickstart-cloud-only): an Anthropic API key and an OpenRouter API key.

Optional either way: Apple Silicon and an MLX model pack for [local models](docs/local-model.md) (the defaults assume
64 GB of memory); Tailscale for the [web UI and API](docs/web-and-api.md) and the iPhone and iPad apps; Google OAuth
clients, a Telegram bot or the shared Chromium for [integrations](docs/integrations.md); Xcode and your own Apple
Developer team to build the [native apps](apps/shaft/README.md) yourself.

**Costs.** Each instance has daily checks per category: $8 for its cloud model, $5 for coding hand-offs, $3 for
consultations and $3 for its own trials (`bin/shaft settings` changes them). Judging has no cap, only an alert at $3 a
day. What a cycle costs depends mostly on the model. [Configuration](docs/configuration.md) lists every limit.

## Quickstart: download the Mac app

The Mac app installs and runs SHAFT for you. Its download is a Developer ID signed, notarized `SHAFT-<version>.dmg`,
attached to the [releases](https://github.com/dgrassi1984/shaft/releases) cut after the Mac app's installer landed;
until a release carries one, use the [terminal quickstart](#quickstart-cloud-only) below, or build the app yourself
([native apps](apps/shaft/README.md)).
The downloaded app checks for updates hourly. When an update is available, **Update to `<version>`** appears above
**What's new** in the sidebar. Open it to review the update and choose whether to install it. Settings lets you turn
automatic checks off.

1. Download `SHAFT-<version>.dmg` from a release that has one, open it and drag SHAFT to Applications. Without
   administrator rights, put it in the Applications folder of your home folder instead (`~/Applications`; create it
   if it is missing): SHAFT needs no admin rights, and finds ChatGPT.app or Tailscale.app there too.
2. Open SHAFT. With no SHAFT installed in `~/SHAFT`, it opens its setup wizard. Read the Welcome page: it states what
   the agents can do and the risks above.
3. **Install** runs and shows each step:
   - git, from Apple's Command Line Tools: macOS asks you to install them in its own dialog when they are missing;
   - the server, cloned into `~/SHAFT` at the newest release that has its template tag;
   - `uv` (a pinned, checksum-verified download) and Python 3.12, both into `~/SHAFT/.runtime` (instances read its
     `bin/` and `python/`, never write them: [SECURITY.md](SECURITY.md));
   - `shaft install`: a git identity for that clone if you have none, the worktrees, and the API, web and scheduler
     services, installed for this Mac only (local mode: no Tailscale, nothing exposed);
   - the app paired with that server over `127.0.0.1` (`shaft web pair --local`), no link to paste.
4. **Model**: choose a provider. OpenRouter takes its API key. ChatGPT signs in to your plan through
   [Codex](docs/local-model.md#codex-plan-routing), with a code shown in the app and entered on ChatGPT's page.
   A custom OpenAI-compatible endpoint takes its URL, key, model name and prices in dollars per million tokens
   (0 for a server of your own), so the daily budgets can count it. The app points every model SHAFT uses at that
   provider (`shaft provider use`) and tests each one. If the provider cannot serve a function such as image
   descriptions, that function stays off and the app says why.
   The step also offers optional [Claude plan sign-in](docs/local-model.md#claude-plan-routing). Select and test
   one of the three setup providers to continue. After setup, sign in or renew in **Settings → Server → Claude**
   on the Mac that runs SHAFT. iPhone, iPad and other Macs show the sign-in state and any estimated expiry.
5. **Your instance**: its name, your name, and its drive (what it is for), started from one of four presets you can
   edit. It is created paused.
6. **Access**: optional grants cover a folder, the browser, web search (a ScrapeBadger key), a Telegram bot,
   and Gmail labels, calendars, Drive, chosen Google Docs and Google Chat (a guided Google Cloud setup). Add more read-only folders
   later in **Instance Settings → Access** or from the composer's **+ → Folder…**. Access also manages whole-mailbox
   Gmail, meeting transcripts, Shortcuts, Reminders, and notes from Claude.
7. **How it works alone**: whether your first reply lets it work on its own on the scheduler or keeps it paused,
   talking only when you talk to it, and its daily budgets.
8. **Say hello** opens its chat: it introduces itself and asks a few questions. Your first answer applies the choice of
   step 7. The page first lists where to find threads and pins, the composer's **+ → Folder…**, dictation and voice,
   **Artifacts** and the Mac's tabs, the instance's **Settings** with **Access** and **Model → Usage**,
   **Appearance**, and **What's new**.

The server stays in `~/SHAFT`; Settings → Server → **Update server** moves it to a newer release
([deploying a release](docs/deploy.md)). Tailscale is optional: Settings → Server → **Use SHAFT from iPhone, iPad or Android**
sets it up later, for the iPhone and iPad apps and the web UI. The app keeps working without it.

**After setup.** **What's new** at the foot of the sidebar lists the recent releases' notes on Mac, iPhone, iPad and
web. Pin a thread with **Chat → Pin Thread** on Mac, the menu or a swipe on iPhone and iPad, or **Pin to top** on the
web: pinned threads come first, the others by last update until you drag one (or use Move Up/Down, ⌥⌘↑/↓ on Mac and
web); then they keep the order you gave them, new threads on top, until **Sort by Last Update**. On Mac, iPhone and
iPad, **Settings → Appearance → Sidebar sections → Thread list** defaults to **Groups**. Choose **Latest message**
(also in the instance's menu as **Sort by Latest Message**) for one list, pins first, then every other thread by latest
message. The choice is remembered on this device. Switching back to Groups restores the hand order. The web list
is unchanged. The instance's **Settings → Model → Usage** shows its calls,
tokens and cost, and where the provider reports it, how much of a ChatGPT or Claude Code plan is used or what an
OpenRouter key with a limit has left. **Meetings → Delete Old Meetings** deletes meetings older than an age you pick,
whole or audio only.

## Quickstart: cloud-only

The developer path, from a terminal. It needs no local model, only cloud API keys.

1. Clone the repository with its `template` branch, and restore the worktrees:

   ```bash
   git clone https://github.com/dgrassi1984/shaft.git
   cd shaft
   bin/shaft setup
   git show-ref --verify refs/heads/template
   ```

   `setup` restores worktrees for existing local or `origin` branches; it does not create a template or an instance
   from nothing. If the last command fails, the clone lacks the `template` branch and you cannot create instances.
   `setup` also installs a `pre-push` hook that refuses to push `instance/*` branches, because their history can hold an
   instance's private data. If another tool already owns that hook, `setup` exits with
   status 1; add SHAFT's refusal to your hook yourself.

   Optionally, put the launcher on your PATH (this guide keeps using `bin/shaft`):

   ```bash
   mkdir -p ~/.local/bin && ln -s "$PWD/bin/shaft" ~/.local/bin/shaft
   ```

2. Copy the secrets template and fill in your keys:

   ```bash
   cp .env.example .env
   ```

   Set `ANTHROPIC_API_KEY` for the instance's model below and `OPENROUTER_API_KEY` for the judges (every default judge
   is an OpenRouter model, as are consultations). `SCRAPEBADGER_API_KEY` is optional, for web search. Never put a
   secret in an instance's config.

3. Install the terminal client's dependencies:

   ```bash
   python3 -m venv .venv-ui
   .venv-ui/bin/python -m pip install -r requirements-ui.txt
   ```

   Without them, `talk` falls back to plain line mode.

4. Create an instance (any lowercase name) and point it at a cloud model through the broker:

   ```bash
   bin/shaft new example
   bin/shaft config example set OPERATOR_NAME="Your Name" LLM_BASE_URL=broker LLM_MODEL=claude-haiku-5-5
   ```

   This edits `instances/example/config.env`. Leave `LLM_API_KEY` empty: the broker adds the key. The name is optional
   (empty means "the operator"). The model is an example; [configuration](docs/configuration.md) lists the routes. The
   template's default points at the local model server, so do not skip this step.

5. Talk to it:

   ```bash
   bin/shaft talk example
   ```

   Leave with `/exit` or Ctrl-D. Run one autonomous cycle by hand with `bin/shaft live example`, then see what it did
   with `bin/shaft status example` or in the control panel, `bin/shaft top`.

6. When you are ready for unattended work and spending, start the scheduler:

   ```bash
   bin/shaft autonomy on
   bin/shaft autonomy status
   ```

   `bin/shaft autonomy off` stops it. `bin/shaft pause example` pauses one instance, `bin/shaft kill example` also
   stops what it is running, and `bin/shaft delete example` removes it (archived first).

## Talking to an instance

- **Terminal:** `bin/shaft talk <name>`, and the `bin/shaft top` control panel.
- **Web UI and PWA** for iPhone and iPad, an OpenAI-compatible chat API and an inbox endpoint, all on your tailnet
  only: [web UI and API](docs/web-and-api.md).
- **Native iOS, iPadOS and macOS apps**: the Mac app on the same Mac without Tailscale, the iPhone and iPad apps over
  your tailnet. [Native app guide](apps/shaft/README.md) and [app API contract](docs/app-api.md).
- **Voice mode** on iPhone, iPad and Mac, and in [CarPlay](apps/shaft/iOS/CarPlay/README.md). The apps also offer
  [composer dictation](apps/shaft/README.md#dictation) and [message read-aloud](docs/app-api.md#17-voices).
  An Apple Silicon server can supply [voices for voice mode and read-aloud](docs/integrations.md#voices-from-the-server).
- **Apple Watch** connects through the iPhone. [Watch app](apps/shaft/README.md#the-apple-watch-app).
- **Share sheet** sends text and files from other apps on iPhone and iPad.
  [Share from another app](apps/shaft/iOS/README.md#share-from-another-app).
- **Siri and Shortcuts** send messages, open chats, and start or stop meeting recordings on iPhone, iPad and Mac.
  [Shortcut actions](docs/integrations.md#the-other-way-a-shortcut-that-talks-to-an-instance).
- **Telegram:** [integrations](docs/integrations.md).

## Optional features

- **Local and self-hosted models**, and routing through a Codex, Grok, Claude or Antigravity plan: [local models](docs/local-model.md).
- **Access grants** cover any number of folders (`shared/<label>/`, read-only unless you allow changes), Gmail labels or the whole mailbox
  with optional drafts, calendars, Drive, chosen Google Docs, Google Chat, meeting transcripts, Shortcuts, Reminders, and notes from
  Claude. Calendar changes that involve other people wait for the operator's approval. Changes to chosen Google Docs
  wait for the operator's **Apply** on the proposal card. Manage grants in the instance's **Settings → Access**, the web **Access** page, or the CLI.
  [Integrations](docs/integrations.md) also covers instance-owned Google accounts, scheduled jobs, images,
  speaking voices, and shared Chromium.
- **Meetings** can be recorded on Mac, iPhone, or iPad. Listen transcribes audio and identifies speakers on an
  Apple Silicon Mac. [Meetings](docs/meetings.md).
- **Artifacts** are interactive pages that instances can publish and the operator can open in the web UI or
  native apps. [Artifacts](docs/web-and-api.md#the-web-ui-shaft-web-on).
- **Reminders** can be set by an instance when its grant is on and managed in the web UI and native apps.
  [Reminders](docs/integrations.md#reminders).
- **Location**: the iPhone app can share where you are, and the instances you choose see it in their prompts.
  [Location](docs/integrations.md#the-operators-location-shaft-location).
- **Evaluation**: trials, the capability battery, model bake-offs and measurement reports:
  [command reference](docs/cli.md).

## Configuration

The root `.env` holds the supervisor's credentials. `bin/shaft settings` shows and changes supervisor settings
(environment first, then `.supervisor/settings.env`, then the default); `bin/shaft config <name>` changes an instance's
`config.env`. Long-running services need a restart to pick up a saved change. Every setting and its default is in
[configuration](docs/configuration.md).

## Backups and moving to a new Mac

Your instances live only on your Mac: their branches, their mind stores under `.supervisor/minds/`, their ignored files,
and the supervisor's state and credentials. To move a setup, stop it, copy the whole project folder and reinstall the
services, as [moving SHAFT to a new Mac](docs/migration.md) describes, including what to back up.

## Documentation

| Document | What it covers |
|---|---|
| [Architecture](docs/architecture.md) | How the pieces fit, the evaluation design, code and memory kept apart |
| [Safety](docs/safety.md) | Every rule the supervisor enforces |
| [Command reference](docs/cli.md) | All `shaft` commands |
| [Configuration](docs/configuration.md) | Every setting and its default |
| [Web UI and API](docs/web-and-api.md) | Terminal client, web UI/PWA, chat API, inbox |
| [App API](docs/app-api.md) | The `/app/v1` contract the native apps use |
| [Native apps](apps/shaft/README.md) | Building, signing and installing the iOS and macOS apps |
| [Integrations](docs/integrations.md) | Telegram, Gmail, Calendar, Drive, Google Docs, Google Chat, jobs, images, browser |
| [Meetings](docs/meetings.md) | Recording, local transcription, speaker voiceprints, and transcript grants |
| [Android device control](docs/android-device-control.md) | Feasibility of phone calls and other app actions from SHAFT Desk |
| [Local models](docs/local-model.md) | Local MLX model, self-hosted servers, Codex, Grok, Claude and Antigravity plans |
| [Moving to a new Mac](docs/migration.md) | Backup and migration |
| [Deploying a release](docs/deploy.md) | Moving a running setup onto a new release |
| [Model bake-offs](docs/bakeoffs/README.md) | How models are compared for an instance |
| [Security policy](SECURITY.md) | Threat model and how to report a vulnerability |

## Development

```bash
bin/shaft setup
python3 -m unittest discover -s supervisor/tests -t .
```

The native apps' Swift package has its own tests (`cd apps/shaft/Packages/SHAFTKit && swift test`). Read
[CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request; coding agents should read [AGENTS.md](AGENTS.md).

## Citing and license

GitHub's "Cite this repository" button uses [CITATION.cff](CITATION.cff). Copyright Daniele Grassi, released under the
[MIT License](LICENSE).

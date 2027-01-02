# SHAFT for iPhone, iPad and Mac

The native chat apps: one SwiftUI codebase, an iOS app
for iPhone and iPad, a native macOS app (not Catalyst), and a notification service and Share extension for each. They talk to
the web service's JSON API, `/app/v1` ([app-api.md](../../docs/app-api.md)), over the tailnet.

## Layout

| Path | What |
|---|---|
| `project.yml` | the XcodeGen spec: every target, setting, entitlement and Info.plist key. `SHAFT.xcodeproj` and `Generated/` are made from it and git-ignored; never edit them by hand |
| `Packages/SHAFTKit/` | the local Swift package every target uses: the API models and client, the long-poll, pairing and the Keychain, drafts, the outbox, push registration, the notification body fetch, and the observable stores the UI reads |
| `Shared/` | the SwiftUI views and view models both apps draw: the chat, feed, composer, documents, artifacts, pairing and settings ([Shared/README.md](Shared/README.md)) |
| `iOS/` | the iPhone and iPad app: its entry point (`SHAFTApp.swift`) and its layouts (`IOSRoot.swift`: the phone's full-screen chat with the conversations in a drawer (`PhoneDrawer.swift`), the iPad's split view) |
| `macOS/` | the Mac app: its entry point, window, menu commands and Settings, and the AppKit text views of Shared's seams (a message's text selects in place with ↩ Reply; the composer's field) ([macOS/README.md](macOS/README.md)) |
| `macOSTests/` | `SHAFTMacTests`: the Mac's Markdown text (`MarkdownAttributed`) and its text views' menu items, with no window |
| `NotificationService/` | the extension both platforms build: it fetches the notification's body |
| `ShareExtension/` | the shared card and item loader for sending content from other apps |
| `MeetingWidgets/` | the iOS extension for the widgets, the controls and the meeting Live Activity (below) |
| `watchOS/` | the Apple Watch app: record meetings on the watch and talk to instances (below) |
| `Editor/` | the documents' WYSIWYG editor (Milkdown, untouched Markdown kept byte for byte): `npm ci && npm run build` writes `supervisor/web_static/editor/`, which the web serves and both apps copy into their bundle as `editor/`; `npm test` checks the round trip |
| `DevServer/` | `fixture_server.py`: the real `/app/v1` over throwaway data, to drive the apps without the live service (below) |
| `ScreenshotTests/` | `SHAFTScreenshots`: a UI test that drives the iOS demo and writes the App Store screenshots ([AppStore/README.md](AppStore/README.md)) |
| `AppStore/` | the App Store listing: text, screenshots, the support and privacy pages, and the scripts that make them |

| Target | Platform | Bundle id |
|---|---|---|
| `SHAFT-iOS` | iOS 26+, iPhone and iPad | `$(SHAFT_BUNDLE_PREFIX).shaft` |
| `SHAFT-macOS` | macOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft` |
| `NotificationService-iOS` | iOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.NotificationService` |
| `NotificationService-macOS` | macOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.NotificationService` |
| `ShareExtension-iOS` | iOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.ShareExtension` |
| `ShareExtension-macOS` | macOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.ShareExtension` |
| `MeetingWidgets-iOS` | iOS 26+, embedded in `SHAFT-iOS` | `$(SHAFT_BUNDLE_PREFIX).shaft.MeetingWidgets` |
| `SHAFT-watchOS` | watchOS 26+, embedded in `SHAFT-iOS` | `$(SHAFT_BUNDLE_PREFIX).shaft.watchkitapp` |
| `SHAFTMacTests` | macOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.MacTests` (unit tests, the `SHAFT-macOS` scheme's test action) |
| `SHAFTScreenshots` | iOS 26+ | `$(SHAFT_BUNDLE_PREFIX).shaft.Screenshots` (UI test, the `SHAFT-Screenshots` scheme's test action) |

All of them use Swift 6 with complete strict concurrency, automatic signing with your local team and bundle prefix. The apps depend on
[MarkdownUI](https://github.com/gonzalezreal/swift-markdown-ui), pinned to exactly 2.4.1.

## Generate and build

Requires Xcode 27 or later and XcodeGen (`brew install xcodegen`).

Create `apps/shaft/Signing.local.yml` before generating the project. This file is gitignored.
Use your Apple Developer Team ID and a bundle prefix you control. The include is required;
create this file even for an unsigned build. Example, from `apps/shaft/`:

```bash
# Working directory: apps/shaft/
cat > Signing.local.yml <<'YAML'
settings:
  base:
    DEVELOPMENT_TEAM: YOUR_TEAM_ID
    SHAFT_BUNDLE_PREFIX: com.example
YAML
```

The app identifier and APNs topic are `$(SHAFT_BUNDLE_PREFIX).shaft`; extensions append
`.NotificationService`, `.ShareExtension` or `.MeetingWidgets` and tests append `.MacTests`. The shared Keychain group also includes
`$(DEVELOPMENT_TEAM)`. For unsigned builds, use illustrative values in the local file.

```bash
# Working directory: repository root
cd apps/shaft
xcodegen generate                       # makes SHAFT.xcodeproj and Generated/ from project.yml
```

Run `xcodegen generate` again after any change to `project.yml` or after adding or removing a source file.

Regenerate the shared app icon catalog from the PWA mark with `python3 apps/shaft/Shared/make_icons.py` from the repository root.

Unsigned builds of every target (what agents and CI run):

```bash
# Working directory: apps/shaft/
xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-iOS -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath build/dd CODE_SIGNING_ALLOWED=NO build
xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-macOS -destination 'platform=macOS' \
  -derivedDataPath build/dd CODE_SIGNING_ALLOWED=NO build
```

Each app scheme builds its notification extension too.
Every build, in Xcode or `xcodebuild` and in any configuration, stamps the apps and extensions from git.
The nearest reachable `v[0-9]*` tag supplies the plain release version. The build number is the HEAD commit count
plus 100, preserving the offset needed after a history rewrite. No version override is needed.
Settings shows the git description with `+changes` when tracked files differ from HEAD.
Building requires git and a reachable release tag; missing tags fail the build.

## Restart the server

Choose **Restart Server** in **Settings → Server** or in **What's new** when the notes cannot load or the server
still runs old code. The server refuses while an instance is replying. The scheduler restarts once its runs end.
When an older server lacks release notes, What's new offers **Update server** on the Mac paired with its own
installation. The sheet reloads the notes after a successful update or restart. The local Mac can also restart
an older server that lacks the restart route once the app verifies the checkout.

## Sign in to Claude

On Mac, iPhone, and iPad, open **Settings → Server → Claude** to see the server's sign-in state and estimated
expiry. Choose **Sign In** or **Renew**, finish in the browser, and paste the code into SHAFT if Claude shows one.
The [server Mac needs Claude Code installed](../../docs/local-model.md#claude-plan-routing).

## Meeting shortcuts

Say "Record a meeting with SHAFT" or "Stop recording my meeting with SHAFT" to Siri, or run
**Record Meeting** or **Stop Meeting Recording** in Shortcuts. On Mac, **Record Meeting** defaults to
**Online** and also offers **In Person**. On iPhone and iPad, add either recording control to Control Center
or choose one for the Action button on supported iPhones. Starting on iOS opens SHAFT to use the microphone.
The Live Activity shows elapsed time and **Stop** on the Lock Screen and in the expanded Dynamic Island.
The Mac Meetings window shows the microphone level while recording, plus a computer audio meter in Online mode.
Open a meeting while it is transcribing to see progress, including the stage and a time estimate when available.
Ready meetings that need an account or have recent unnamed voices appear in the sidebar's Meetings count and in
Work's **Meetings to name or file** section. **Name Voices** opens the Speakers section. **Leave Unnamed** stops asking for the names,
and **Undo** in Speakers or **Undo Leave Unnamed** in the meeting's menu shows the voices as needing names again.
Undoing brings the meeting back to that section for naming only if it became ready in the last 7 days.
A meeting without an account remains waiting to be filed.
The Work badge counts items instances are waiting on the operator for. Due reminders appear in Reminders.
Use **Open Thread** to go to a reminder's open conversation. On servers that support it, **New Thread** opens
an empty conversation without sending a message. For the operator's own reminder, the app uses the only available
instance or asks which instance to use if several are available.
When ready, **Copy Transcript** copies the full Markdown transcript and **Download Transcript…** saves a plain-text transcript (`.txt`). See [Meetings](../../docs/meetings.md).

## Mac permissions

**Settings → Permissions** is available before pairing. Opening it does not ask for access. Use **Allow…** to
ask macOS or **Open System Settings** to change a permission you refused. macOS reports whether Screen Recording
is allowed. If SHAFT has already asked for it and access is still off, the row points to System Settings.

macOS does not report System Audio Recording or Local Network permission to SHAFT. The first online recording
asks for System Audio Recording. If the call is playing and its sound is missing, use the recording warning's
**Open System Settings** button. Check Full Disk Access in System Settings on the Mac that runs SHAFT.
The Reminders row checks authorization on that Mac once the app can identify it as the server.

The setup wizard's **Permissions and voice** step offers notifications, microphone, speech recognition and
screen permissions, and shows where to check system audio. Co-work listening and meeting recording suggestions
are optional and off by default. **Show Co-work in the sidebar** adds a row after Unread on Mac, iPhone and iPad.
Tap it to open today's Co-work thread or start it. The sidebar switch is separate from Co-work listening.
Give an instance screen access in that instance's **Settings → Access**.

## Widgets and controls

| Widget | Where | Shows |
|---|---|---|
| **Waiting for You** | Home Screen (small, medium), Lock Screen, StandBy | approvals, questions, asks, drafts, contacts, logins, SSH hosts, due reminders and meetings to name or file. Tapping the widget opens Work and the circle completes a reminder. |
| **Artifact** | Home Screen (small, medium, large) | the list or text of one artifact or document: open items first, then finished ones where there is room, or why there is nothing to show. Choose it in Edit Widget, then tap the widget to open the page in SHAFT. |
| **Instance** | Home Screen (medium) | a chosen instance's state and last line, with **Write**, **Dictate** and **Talk** |
| **Talk** | Lock Screen | opens voice mode with a chosen instance |
| **Talk**, **Dictate**, **Write** | Control Center, Lock Screen, Action button | the same, as controls |

- The extension reads the server with the app's pairing (`WidgetLoader` in SHAFTKit) and keeps the last answer: with
  the Mac out of reach a widget shows it dimmed, with its time.
- iOS can show the titles and text of SHAFT widgets, including Artifact, while the iPhone is locked. This depends on
  Settings > Face ID & Passcode > Allow Access When Locked. Turn off the widget entries there to hide their content
  while the iPhone is locked.
- They refresh every 30 minutes and when the server sends a WidgetKit push (docs/app-api.md §11.5). When the app leaves
  the screen, it also asks for a refresh if the widget content changed or the app cannot tell. The Artifact widget
  retries after 15 minutes when the Mac is unreachable, needs a SHAFT update, or could not read the page. The push carries
  no content. The system decides when a refresh really runs.
- A widget has no text field and no microphone, so Write, Dictate and Talk open the app (`StartChatIntent`, `ChatScreen`).
  They are intents, not `shaft://` links, which any app can open. The Lock Screen runs no widget button: its Talk is
  a link with a key made from the pairing (`ChatStartLink`).
- The extension's App ID needs Push Notifications, and its profile must carry it.

## Share from another app

Choose SHAFT in the Share sheet on iPhone, iPad or Mac to send text, links and files to an instance. Pick the
instance, add an optional note, and send using the app's pairing. Non-web pictures such as HEIC are converted to
JPEG with their orientation applied. A message takes up to 10 files, each up to 20 MB. Compress folders before sharing.

On the Mac, the Share extension is off by default. Turn on **Show SHAFT in the Share menu** in
**Settings → General**, or in the setup wizard's **Permissions and voice** step. The switch reflects the Mac's current
setting, including changes made in System Settings.

## Message attachments

On Mac, iPhone and iPad, choose **Download All** below a message with several attachments to save them as one zip.
Press the button again during the download to cancel it.

## Email previews

In chat and Unread, a Gmail link to a received email opens a sheet. Links alone in the final paragraphs appear as cards.
The sheet opens the cited message and lets the operator expand the rest of the thread. Open in Gmail opens the original.
Remote images load only when the operator chooses Show images for that message.

## Artifacts

On servers that support artifact deletion, choose **Delete…** from an artifact row's context menu or the
open artifact's **Artifact actions** menu in the Artifacts panel. On iPhone and iPad, swipe the row left
and tap **Delete**. Confirm to remove the artifact and its sidebar pin and close its open comments.
The instance hears of the deletion with the operator's next message or at its next cycle.
Archived chats hide the action.

## The demo

The iPhone and iPad pairing screen offers **Try the demo**: the real app over sample data built into SHAFTKit
(`Packages/SHAFTKit/Sources/SHAFTKit/Demo/`). `DemoServer`, a `URLProtocol`, answers the `/app/v1` routes the app and
its watch relay use for three sample instances, and refuses every other host, so nothing leaves the device. Nothing is
saved to the Keychain; the demo's drafts and outbox live in a temporary folder that Leave the demo (Settings) removes,
and a relaunch starts unpaired. It is how App Review sees the app working, since no reviewer can reach a server on a
tailnet. A Debug build opens it at launch with `SHAFT_START_DEMO=1` (`SIMCTL_CHILD_SHAFT_START_DEMO=1` through
simctl), so the watch app has the iPhone's sample instances.

## Try it against a fixture server

`DevServer/fixture_server.py` runs the web service's own `/app/v1` (app_api, web_chat, documents, comments,
feedback, the push fan-out) on `127.0.0.1` over a temporary folder it seeds: three instances (`INSTANCES` in the fixture), a chat with every item
kind (tundra's thread holds its cycle's answer, "⏾ from its cycle"), an earlier chat (its From feed holds an answer
for it, "re: «title»"), documents with comment threads. It fakes only what lies outside the web service: the tailnet
login, the API a reply streams from (a scripted reply; "fail" in a message fails it, "slow" streams for a minute, "wide" exercises wide tables and code),
APNs (each push is written to `<dir>/pushes/` with apns.py's payload, and handed to a simulator with `--simctl`) and
the instances' live state. It refuses the real `.supervisor/` and the ports of the running services.

```bash
# Working directory: repository root
python3 apps/shaft/DevServer/fixture_server.py serve --dir /tmp/shaft-fixture --port 8899 --simctl <simulator udid>
python3 apps/shaft/DevServer/fixture_server.py pair --dir /tmp/shaft-fixture --port 8899 --name iphone-app
python3 apps/shaft/DevServer/fixture_server.py act --dir /tmp/shaft-fixture --port 8899 question <name> "Archive it?"
```

The server exits if its `--dir` disappears or it goes 12 hours without a request. A request or open stream keeps it
running. Set `--idle-hours` to change the timeout or use `--idle-hours 0` to disable it.

Use one of the seeded names for `<name>`; `act` defaults to the first when the name is omitted.
Use `act ... work <name>` to seed waiting, stuck, scheduled, delivered and open work, and an upkeep task.
The records link to a fixture promise, document and messages, so the real Work API serves the list and details.
Use `act ... pdf <name>` for a message with a PDF to mark on an iPhone or iPad.
Unsent marks stay on the device and are excluded from backups. The app removes drafts older than
30 days at launch and deletes a server's kept PDF marks when the operator unpairs or forgets it.
Use `act ... photo <name> [instruction]` to request a photo in From. Answer from the card. `act ... talkphoto` asks
as in the reply to a spoken message: start Talk in From before running it, and the request also shows there.
`act ... confirm <name>` asks for a yes or no, as an approval does; with Talk open in From its card shows there too, and the
reply to the tap is spoken.
Use `act ... word <name>` for a message with a Word file; `DevServer/mac-word.drive` opens it from its chip.
Use `act ... meeting filed` to seed a transcribed meeting already filed, with voices to name.
The fixture has work filing switched off (`SHAFT_WORK_MODEL=none`).

Use `act ... map <name>` to add a map with three routes between Bologna Centrale and Porretta Terme,
or `act ... mapstops <name>` for a route with three stops. The lines and travel times are invented.
A map card offers directions, alternative routes, stops, a live map, and saving a usual road.
Saved roads can be removed in the instance's General settings.

The fixture accepts each device's APNs topic unless `SHAFT_APNS_TOPIC` is set, which restricts registration to that topic.
`serve` prints a pairing link; type or paste it into the app. `act` (with the same `--dir`, `--port` and `--simctl`)
makes an instance send a message or a question (with its push), change its state, write a document, pin a card in
Main (`card <name> [id] [title] [body]`, the same id again replaces it), pin a document to the sidebar
(`docpin <name> <path>`), or have a chat
past the 80-turn window (`long`), or fill an instance with threads of every kind for the sidebar's groups, Older and Archive (`crowd <name>`). Settings writes stay in the fixture's own instance files. Service restarts change
fake records only; no CLI or launchd runs. `act ... services busy "<name> replying"` makes the API refuse a restart
and gives a scheduler drain that waiting line; `act ... services busy` clears it. `act ... services drain-end`
finishes a pending drain with a new fake pid. Cancel is available in the app. `act ... version 0` (or `version
missing`) simulates an older server. The everyday app accepts both responses. The Mac setup wizard requires API 1.
Use `act ... version` to restore the normal response. Update server itself runs `shaft deploy`
locally, which a fixture run has not: it shows only for a loopback pairing with `~/SHAFT` installed. Run
`python3 apps/shaft/DevServer/test_fixture_settings.py` to check the settings and service routes without opening an app.
The setup wizard's routes (`/app/v1/setup/*`, docs/app-api.md §18) answer as the real verbs would, over the fixture's
folder: OpenRouter is off until a key is set (only the key's name is kept, in `<dir>/setup.json`), a model whose name
contains "fail" fails its check, `new` makes the instance's folders here (paused until the first reply), and
`first-reply` is the real verb; `test_fixture_setup.py` walks them from Model to Say hello. Access: `share` is the real
check on the fixture's own instance (a folder inside the checkout is refused, as on a real server), `browser install`
records a fake Chromium version, `/setup/telegram` refuses a token without `:` or containing `bad`, `telegram on` writes
a live service record (never launchd), and a pairing code is "sent" to the bot 3 s after the wizard asks for it.
The fixture serves invented Signal and WhatsApp conversations. Use `act messenger signal needs-keychain` to
exercise the permission prompt, then `act messenger signal ready` to simulate choosing **Always Allow** on the
server Mac. Use `act messenger whatsapp needs-disk-access` to exercise the Full Disk Access instructions.

A Debug iOS build may load plain `http://` from this machine (`NSAllowsLocalNetworking`, added to the built
Info.plist by a Debug-only build step in `project.yml`); a Release iOS build keeps App Transport Security whole. The
Mac app gets `NSAllowsLocalNetworking` in every configuration (its setup wizard talks to the server on 127.0.0.1) and
runs outside the App Sandbox (hardened runtime only); its notification extension stays sandboxed.

For a simulator build that keeps the Keychain entitlement, sign it locally (never registers anything with Apple):

```bash
# Working directory: apps/shaft/
xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-iOS -destination 'platform=iOS Simulator,name=iPhone 17' \
  -derivedDataPath build/dd CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual build
xcrun simctl install booted build/dd/Build/Products/Debug-iphonesimulator/SHAFT.app
xcrun simctl openurl booted shaft://chat/<name>      # opens that chat, as a notification tap does
xcrun simctl openurl booted shaft://chat/<name>/<cid> # one thread of it (`from`: its From feed)
xcrun simctl openurl booted 'shaft://page/wisp?slug=checklist' # opens an artifact
xcrun simctl openurl booted 'shaft://page/wisp?path=Lists/Week%20plan.md' # opens a document
```

### The Mac app against the fixture server

A Debug build of the Mac app can run unsigned from a terminal. Such a build has no Keychain access group (that needs
the team's signing), so `SHAFT_DEV_DIR` keeps its pairing, drafts and outbox in a folder instead, and
`SHAFT_DEV_PAIR` pairs it at launch with the link `serve` printed (Debug builds only: `macOS/MacDevSession.swift`;
a Release build, or a Debug build without `SHAFT_DEV_DIR`, uses the Keychain):

```bash
# Working directory: apps/shaft/
xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-macOS -destination 'platform=macOS' \
  -derivedDataPath build/dd CODE_SIGNING_ALLOWED=NO SHAFT_BUNDLE_PREFIX=dev.try build
cp -R build/dd/Build/Products/Debug/SHAFT.app /tmp/ && codesign --force --deep -s - /tmp/SHAFT.app
SHAFT_DEV_DIR=/tmp/shaft-mac SHAFT_DEV_PAIR='http://127.0.0.1:8899/pair?t=…' /tmp/SHAFT.app/Contents/MacOS/SHAFT
```

A dev run requires a bundle identifier that starts with `dev.`. The app refuses to start with any other identifier
or with no identifier to protect the installed app's preferences, including the setup wizard's progress.
Build with `SHAFT_BUNDLE_PREFIX=dev.<anything>`, as in the example above. The fixture fakes
`kill` (a pause) and `delete` (its folder goes, the archive line as `shaft delete` prints it) for Settings → Instances.

`SHAFT_DEV_DIR` stores credentials as JSON on disk and accepts only loopback servers
(`127.0.0.1`, `localhost`, or `::1`). Use Keychain pairing for a tailnet server.
Development runs ask for notification permission only with `SHAFT_DEV_NOTIFY=1`;
an ad-hoc build still receives no APNs token.

`SHAFT_DEV_DRIVE=<script>` drives it from a script of steps (`macOS/MacDevDriver.swift` lists them: open a chat, keys
such as `return`, `shift+return`, `cmd+return`, `option+down`, `cmd+.`, `cmd+shift+n` and `slash`, typing, selecting
text in a message and picking from its right-click menu, Select text, menu bar items, pasting a file, the file preview sheet, the
documents, an earlier chat, Retry on a message not sent, closing the window, a notification click, the time a chat
takes to load, snapshots of the window and its sheet, a preference set for the run only with `pref`, and each Settings pane drawn
with `settingsshot` in a window off every screen, or under the desktop picture with `SHAFT_DEV_UNDER_DESKTOP=1` so a
`screencapture -l` also draws its vibrant sidebar), logging each step and what it changed to stdout. Typing goes through the app's own event
queue, and key combinations through the window, then the menu bar, then the first responder, as AppKit routes them.
Snapshots are the window's own drawing: vibrant areas (the sidebar, the inspector's text) come out blank or dark.
SwiftUI's own buttons cannot be pressed from a script (the steps call what they call instead), and on a locked screen
the window takes no mouse moves (hover) and runs no animations (an inspector opened with one stays 0 wide). On a locked or sleeping screen every window counts as covered, so the chat neither
polls nor is marked seen there: `SHAFT_DEV_PRESENCE=front` (or `shown`) says the window is in front (or shown behind
another app's, which also polls and marks seen) instead. With `shown`, opening a page or a chat leaves the window there.

To time the chat screen, grow an instance's Main with answers the size of real ones (`fixture_server.py act ...
rich <name> 160`), run a Release build compiled with `SWIFT_ACTIVE_COMPILATION_CONDITIONS=DEBUG` (a Debug build's
Swift is several times slower) behind other windows (`open -g`), and drive it with `open`, `until`, `scrollfeed <dy> <n>`
and `earlier`. Every build logs each main-thread stall of 100 ms or more (`Packages/SHAFTKit/.../HitchMonitor.swift`)
with the transition under way; read them, with the transitions' own times, on any Mac or device:

```bash
/usr/bin/log show --last 1h --predicate 'subsystem == "SHAFT" AND (category == "Hitches" OR category == "Transitions")'
```

`tab open|behind|window <path>` follows a link as a click, ⌘-click or ⌥-click does, `tab show <n>`, `tab split`, `tab pin`,
`tab popout` and the others in `MacDevDriver.tab` work the window's tabs, `tabs` logs them, and `tabdrag <n> <x> <y>`
drags one. `tabmiddle <n>` middle-clicks the nth tab (from 1, the chat's aside). `tab place <name>` opens a
section of the sidebar in a tab, `tab hover <n>` shows a tab's title and `tab icon` its icon picker. Each middle press is in the
Mac's log: `log show --last 5m --predicate 'subsystem == "SHAFT" AND category == "Tabs"'`. `tab thread <n>` opens the nth thread
of the instance in use in a tab, `siderow <n>` and `cmdsiderow <n>` choose a row of the sidebar as a click and a ⌘-click do.
`work` opens Work and `workdetail <id>|<instance> <id>|<n>|routines|upkeep|cycle` opens a work's detail, Routines, Own upkeep, or the first live cycle without a work ID.
`docwindow <path>` opens a document of the open chat in a window of its own (the pop out); `SHAFT_DEV_DOC_EDIT=1` opens
such a window straight into editing in place, `webjs` reaches its editor and `websnap <name>` draws a web view (a window's
own snapshot leaves an out-of-process page blank).
`artifactdelete <slug>` in the Mac dev driver runs the confirmed Delete action in the open Artifacts panel.
`SHAFT_DEV_SAVE_DIR=<folder>` writes what an artifact's Download menu and a deck's Export make straight to that folder, with no
save panel. File preview Download writes there too. Dragging a chat attachment copies its file or fulfils its file promise
there instead of beginning a system drag. Print writes `<slug>-print.pdf` there without opening the print panel.
The driver's `webjs <script>` step runs script in the window's web view (a window that is not in front gives
its page no clicks); `webclick <x> <y>` hands the page a real click all the same. While the screen is locked the page
sleeps: a `webjs return 1` after the click wakes it.
`SHAFT_DEV_FRAMES=<file>` adds a line per second of frames drawn and frames late (`Shared/Support/FrameMeter.swift`).

A chat that opens blank until scrolled: run `DevServer/mac-feed-blank.drive` on that seed; its `feedgeom` lines log
where the feed is and whether what is on screen of it draws anything (`BLANK` when not).
For a chat that keeps scrolling by itself, run `DevServer/mac-feed-loop.drive` on the same seed; `feedwatch <seconds>`
logs changes in scroll position and height, whether the feed draws anything, whether it settles, and the moves it made;
after `feedmute on` (the last row's marker taken for silent) it must still settle, with no more than a few moves.

To check the document-opening crash, seed a long chat with `fixture_server.py act ... long <name> 120`
for the instance `mac-doc-open.drive` opens.
Run the Release build with `SWIFT_ACTIVE_COMPILATION_CONDITIONS=DEBUG` and Debug's
`NSAppTransportSecurity.NSAllowsLocalNetworking=true` Info.plist entry, then set
`SHAFT_DEV_DRIVE=DevServer/mac-doc-open.drive` and repeat. The `MacDev*` helpers require `#if DEBUG`.
This is a manual reproduction procedure; no current failure rate is established.

A process started directly stays behind other apps: start the app with `open -n` (`--env` for the variables, `--stdout`
for the log) when its window must be in front. The `activate` step then takes the front, and takes it again before each
`capture`, since another app may take it back; `capture` logs whether the window has the keys and where the pointer is.

### The setup wizard in a dev run

An unpaired Mac app chooses its first screen from `~/SHAFT` (`macOS/Setup/SetupGate.swift`): no `~/SHAFT/.git` opens
the setup wizard (Welcome, Install, then on the pairing Install made: Model, Your instance, Access, How it works alone
and Say hello, whose page lists where things are in the app before it opens the new instance's chat; its Welcome's
"Connect to an existing SHAFT" is the pasted-link pairing), and an install that is there is paired with on its own (`shaft web pair --local`, no link). A loopback pairing the
server no longer knows (`401 unpaired`) is deleted and paired again once on its own; a second loss shows the error.

Debug builds only, these move the install away from the real `~/SHAFT` and the newest release:

| Variable | Effect |
|---|---|
| `SHAFT_DEV_HOME=<absolute path>` | the home the server goes into (`<path>/SHAFT`). With `SHAFT_DEV_DIR` and without this, `<SHAFT_DEV_DIR>/home`: a dev run never reaches the real `~/SHAFT` |
| `SHAFT_DEV_SERVER_REPO`, `SHAFT_DEV_SERVER_REF`, `SHAFT_DEV_TEMPLATE_REF` | clone that origin at that branch or tag, and make that ref the `template` branch, instead of the newest tagged release. All three or none: a partial set stops the app at launch, naming what is missing |
| `SHAFT_DEV_SETUP=<step>` | open the wizard at a step after Install (`model`, `instance`, `access`, `alone`, `hello`) on the run's own pairing: with `SHAFT_DEV_DIR` and `SHAFT_DEV_PAIR` (a fixture server's link) its steps run against the fixture, with nothing installed |

The Install step really runs the commands (the Command Line Tools check, `git clone`, the uv download, `shaft install`,
which installs the services with launchd): run it only on a Mac or user account meant for it.
If the Command Line Tools are missing, someone with an administrator account on that Mac must install them.
After the pair step the wizard goes on to Model while the server has no instance (or this wizard made one already);
a server with instances opens the app. The Model step's "Sign in" for ChatGPT runs `shaft codex login --json` from the install. The app tries
to open the relayed `url` once and shows the page link and `code` with copy controls. It shows recent `say` lines
while waiting. If the page is still missing after 20 seconds, it shows a notice and the executable path from `codex`.
A final `ok` reports success or carries an `error`. Cancel terminates the command, which stops Codex.
The Model step also offers optional Claude sign-in. Continue after saving and testing the chosen setup provider.
After setup, sign in or renew in **Settings → Server → Claude** on the Mac that runs SHAFT. iPhone, iPad and
other Macs show the sign-in state and estimated expiry when available.
The Access step grants the
non-Google rows through `/access/<n>`, `/setup/secret` and `/setup/telegram*`. The optional **Signal and WhatsApp**
row guides the operator through Full Disk Access for SHAFT and **Always Allow** for Signal on the server Mac.
Continue grants every conversation for each selected app. Choose individual conversations later in the instance's
**Settings → Access**. The optional **Apple Reminders** row guides the operator through macOS Reminders access on the
server Mac and grants all lists or chosen lists (adjustable later in **Settings → Access**). The Google
rows (mail labels, calendars, Drive, Chat) are granted by "Set up Google…" (`macOS/Setup/GoogleStep.swift`): five
cards into Google Cloud (a project, the APIs, the audience published In production, the Data Access scopes, a Desktop
app client), then the client's JSON dropped or chosen and sent on `shaft google client google --json`'s stdin, the
sign-in through `shaft google login google <address> --client google --json` (the app opens its `{"url"}`; Cancel
terminates it; a client sent meanwhile ends it), and the pickers (`/google/google/labels|calendars`), which start
from the server's grants: Apply reads `/access/<n>` again and sends only the difference, in order (a cleared control
is a revocation, "can change events" cleared a `revoke` with `writable`). Where it
got is kept in `setup.state` (never the JSON); a ticked Google row still off stops Continue on Access. Against the
fixture server those two commands cannot run (nothing is installed): `fixture_server.py act google` signs the account
in on the fixture's folder instead, so the pickers and grants can be driven.

After setup, the instance's **Settings → Access** on the Mac that runs SHAFT offers **Add Google Account…** and
**Set Up Telegram…**. Google account setup can reuse a saved Desktop client or guide the operator through creating
one in Google Cloud. The server handles sign-in through its loopback app API. **Cancel** stops a pending sign-in.
The operator grants access from the new account's card. The Telegram sheet starts the service and waits for pairing using the wizard's
same setup steps. See [Integrations](../../docs/integrations.md) for both flows.

### How a spoken message was said

Talk, Co-work and the watch relay measure pauses, the pitch at the end of a phrase, stressed words, loudness and pace
from the sound the transcriber gets (`MannerListener`, `MannerTracker`), and send them beside the text as `manner`.
The transcriber gives a word's times only some seconds after a turn is sent, so `MannerAlignment` estimates them from
the pauses and the length of the words. The text is never changed, only numbers are kept, and what was not clear (noise,
the instance's own voice, text that does not fit the sound) is left out. **Notice how I say it**, in an instance's
Settings → Voice, switches it off. Dictation into a text field, the web and the Android app do not measure it.

Pauses, pace, pitch, pitch movement and loudness are compared with the speaker's usual ones: running medians of the
turns measured so far, recent ones weighing more, kept in memory as counts for as long as the listening session lives.
Until enough was heard, the message says that there was nothing to compare with (`not_compared`), rather than leaving it
out. Usual loudness is kept for each microphone and level (`MicrophoneInput`, asked once a second and
when a turn is measured), so changing either
stops only that comparison. A difference in the whole turn is sent once (`turn`), and a phrase carries only what is its
own. Pace is letters a second without the pauses. A word of two letters counts as stressed only when it stands out from
both its neighbours, since its place is an estimate. Another person's voice in the room is not told apart.

### Voice against the fixture server

Voice mode asks for the microphone and speech recognition the first time it opens, and needs the
on-device speech model of its language (English or Italian). A missing model is offered as Download on the voice
screen, a system download that runs only on that tap. The Talk button shows for an instance whose `voice_mode` is `on`
(its Settings → Voice). The fixture server's voice replies are scripted: a question containing "tool" runs two tools
first (the working sound), one containing "slow" thinks 4.5 s in silence first (the waiting sound), one containing
"long" gets a long answer (room for a barge-in), one containing "good night" a goodbye that closes the conversation,
anything else a short one.

In Talk's voice settings, **Close after silence** defaults to 1 minute. Choose 5, 10 or 20 minutes, or **Never** to
keep the microphone on through silence.

End stops the microphone and the voice at once. What you had just said is still your last turn: the transcriber writes
down the rest of it, it is sent once, and the reply comes in writing in the same thread. A reply under way goes on at the
server and is only written. Words said over the reply that nothing had settled yet are added to it and do not stop it;
"stop" said alone still does. Where only Send sends (Send automatically off), and when you switch language, the words go to
the message box instead. On the iPhone a background task keeps the app awake until they are sent.

The instance closes the conversation too, when you take your leave: it writes `[end talk]` at the end of its goodbye, the
server takes the mark out and sends `closes_talk` with the reply's `end` (docs/app-api.md §6.1), and a second and a half after
the goodbye was heard the voice screen, or CarPlay's, closes and lets the microphone go. Anything you say before then keeps
the conversation open. On the Watch it is the same.

Debug builds take two test hooks from the environment (`Shared/Voice/VoiceSetup.swift`, read when a session starts):

| Variable | What |
|---|---|
| `SHAFT_DEV_VOICE_FILES=<path>@<seconds>[,<path>@<seconds>…]` | recorded speech instead of the microphone: each file is heard at its offset from the session's start, at real time, with silence between and after. No permission is asked. A relative path is taken from `SHAFT_DEV_DIR` (the Mac), else from the app's Documents folder |
| `SHAFT_DEV_VOICE_PHOTO=<path>` | shows Photo in voice mode on the iPhone or iPad simulator and attaches the image at that path when tapped. An absolute path or a path relative to the app’s Documents folder |
| `SHAFT_DEV_VOICE_SILENT=1` | the silent audio graph: nothing is played aloud and the microphone is never opened. Alone, the session hears silence |

Use both together for a run that neither listens nor plays aloud. A value that cannot be used (a malformed item, a
file that is not there) stops the session with what is wrong, shown on the voice screen; it never falls back to the
microphone. The speech model must already be installed: a test run never downloads it. Make the speech with `say -o`
(written to the file, never played):

```bash
mkdir -p /tmp/shaft-voice
say -o /tmp/shaft-voice/tools.aiff "Could you use a tool to check the garden notes"
say -o /tmp/shaft-voice/long.aiff "Tell me the long story of the lanterns"
say -o /tmp/shaft-voice/barge.aiff "Wait, which lantern is by the door"
```

iPhone Simulator: `SIMCTL_CHILD_` passes a variable to the launched app. The Simulator reads the Mac's files; otherwise
copy them into `$(xcrun simctl get_app_container booted <bundle id> data)/Documents/` and give the bare file name.

```bash
# Working directory: apps/shaft/
xcrun simctl install booted build/dd/Build/Products/Debug-iphonesimulator/SHAFT.app
SIMCTL_CHILD_SHAFT_DEV_VOICE_FILES=/tmp/shaft-voice/long.aiff@2,/tmp/shaft-voice/barge.aiff@14 \
SIMCTL_CHILD_SHAFT_DEV_VOICE_SILENT=1 \
  xcrun simctl launch --terminate-running-process booted <bundle id>
```

The Mac app (paired in `SHAFT_DEV_DIR` as above), with the files in that folder and a drive script: `menu Talk` opens
the voice panel; `voicewait <state> <seconds>` waits for the session to reach `listening`, `userTalking`, `thinking`,
`speaking` or `ended`; `voicestate` logs its state, your transcript, the sentence spoken (marked when it is a status
line), the status line, the voice substitution, the last turn's delay and Mute.

```bash
# Working directory: apps/shaft/
cp /tmp/shaft-voice/tools.aiff /tmp/shaft-mac/
cat > /tmp/shaft-mac/voice.drive <<'DRIVE'
open tundra
menu Talk
voicewait thinking 20
voicewait speaking 30
voicestate
voicewait listening 60
voicestate
quit
DRIVE
SHAFT_DEV_DIR=/tmp/shaft-mac SHAFT_DEV_VOICE_FILES=tools.aiff@1 SHAFT_DEV_VOICE_SILENT=1 \
  SHAFT_DEV_DRIVE=/tmp/shaft-mac/voice.drive /tmp/SHAFT.app/Contents/MacOS/SHAFT
```

The audio graph follows the system's changes by itself (`VoiceAudioGraph`): an engine configuration change (a device
added or removed, another input picked) starts the engine again, and so does an iOS route change that adds or removes a
device. An iOS interruption (a call, Siri) pauses it until the system says the app may resume. A session goes on with
the iPhone locked (`UIBackgroundModes` `audio`). The hooks cannot show any of this: it needs a device.

### Message receipts

When an instance's message comes into view in an open, frontmost chat, SHAFT sends a shown receipt for that message.
Use **Mark as Read** in the message's context menu to mark it explicitly. A reply sent to the message, an answer to
its question card, a reaction or a thumb also marks it read. Copying, scrolling past and listening do not mark it read.
The app sends queued receipts when it can reach the server again.

### Dictation

The composer's 🎙 (beside Send; Chat → Dictate, ⇧⌘D, on the Mac) writes what you say into the field as you say it,
after what is already there, with the same on-device transcriber and speech model as voice mode
(`Shared/Composer/FieldDictation.swift`, SHAFTKit's `DictationText`). Every other field for words to an instance has
its own 🎙 (`Shared/Composer/DictateButton.swift`): the answer in a ↩ Reply card, a comment on a document or artifact,
the Cycles feedback, a thumb's reason, a question's Other answer, a Google Chat or email draft, a message to a contact,
a queued message being edited, a standing order, a group's instructions and its entries, and the message a page wrote for
you to send (`Shared/Artifacts/PageMessageSheet.swift`): there the words go in at the caret, and nothing already written is removed.
One field listens at a time: starting in another stops the first, its words kept. ⇧⌘D goes to the Reply card whose answer has the keyboard,
else to the main field. Nothing is sent: tap 🎙 again, type, paste
or send to stop, and the text stays as it stands. On the Mac dictation goes on while the window is covered, minimized
or hidden, and while another chat or pane is on show: a capsule under the header ("Dictating to …",
`macOS/DictationPill.swift`) opens the chat it writes to or stops it. Closing the window stops it. On iOS it stops when
the app goes to the background or the field goes away. Its menu (long press on iOS, right-click on the Mac) picks English or
Italian, remembered per instance with voice mode's language. It plays nothing, so it listens without voice processing
and other apps' sound is not ducked. A refused permission or a missing speech model comes up as an alert with Open
Settings or Download. The iOS 27 Simulator reports no on-device transcriber, so it shows that alert; drive it on the
Mac with the voice test hooks above and the driver's `menu Dictate`, `dictationwait <phase> <seconds>` and `dictation`
steps:

```bash
# Working directory: apps/shaft/
say -o /tmp/shaft-mac/dict.aiff "Please check the garden notes tomorrow morning"
printf 'open tundra\ncleardraft\nmenu Dictate\ndictationwait listening 20\nwait 7\ndictation\nmenu Dictate\ndictation\nquit\n' \
  > /tmp/shaft-mac/dict.drive
SHAFT_DEV_DIR=/tmp/shaft-mac SHAFT_DEV_VOICE_FILES=dict.aiff@1 SHAFT_DEV_VOICE_SILENT=1 \
  SHAFT_DEV_DRIVE=/tmp/shaft-mac/dict.drive /tmp/SHAFT.app/Contents/MacOS/SHAFT
```

### Co-work on Mac

Co-work settings show whether listening is ready or paused and offer fixes for missing permissions and speech models.
Co-work pauses for other processes using the microphone, with exceptions for the macOS Siri, Voice Control and Sound
Recognition services.
Turning Co-work on or changing its language checks permissions and the model, including in Hold mode. The setup wizard
also offers both English and Italian speech models.
Co-work checks microphone availability while it is enabled. When Co-work is off, it responds to pairing
and settings changes and retries any unsent request that still needs to be saved to disk.
The global Talk shortcut works while Co-work is on. Wait for the listening sound before speaking. Hold the shortcut
and release it to send, or tap once to start and again to send. A tap waits for the microphone to become ready.
Releasing a hold before it is ready, or a pause or start failure that prevents listening, gives a short sound and a
notice at the top of the screen. Press Talk again to retry a failed start.
Co-work ignores its own voice while a reply is spoken. To interrupt a reply, press Talk or say a short phrase over it. A
single word over it ("stop", the name) works only where the transcriber catches it, which over continuous speech it
seldom does.
Co-work settings warn about shortcuts already assigned in System Settings → Keyboard → Keyboard Shortcuts.
macOS still lists F12 and ⇧F12 for the removed Dashboard; the check does not count those, nor shortcuts that need fn.

### The Apple Watch app

The watch holds no server credential. When the iPhone is reachable, it asks the iPhone app over WatchConnectivity (`iOS/WatchRelay.swift`; the messages are SHAFTKit's
`Watch/WatchProtocol.swift`, which the watch target compiles as a file). The iPhone lists the instances, sends what was
dictated as a voice message (`voice=1`, the watch's own `mid`), follows the reply to its end (`WatchTurn`) and pushes it
back with its language, the instance's voice for it and the sentences to speak. For a reply too large for WatchConnectivity,
the iPhone sends the beginning and points the operator to the full reply on the iPhone. The watch cannot ask the server for a
voice of the server's (Pocket, ZONOS), so the iPhone has each sentence made after the reply and sends it as an AAC clip
(`WatchSpeechClip`, SHAFTKit `Voice/WatchSpeech.swift`); through the mailbox the Mac puts the clips inside the answer.
The watch says a sentence whose clip does not come in time in its own voice. Every device waits as long for the server
before its own voice stands in (`ServerSpeech.patience`), so an instance sounds the same on the Mac, the iPhone (voice
mode, CarPlay, ▶) and the watch. iOS wakes the iPhone app for a watch
message and gives it a short while. While waiting, the watch checks the saved message and chat about every three
seconds for two minutes, then every ten seconds. Each check wakes the iPhone again and reads the feed once.
Opening an idle talk screen reads the last written reply from the iPhone. Through the mailbox it can follow a running reply.
The waiting turn survives the watch app being ended for up to 24 hours. Recent replies are read aloud once, even
when recovered by a check. Automatic speech waits until the reply's talk screen is open, the app is in the foreground
(including with the wrist lowered), and no meeting is recording. The send must be less than ten minutes old.
Play is available for older replies. A reply with a known turn is reported as shown when its text comes into view in
the active talk screen. Tap **Mark as Read** below it to mark that reply. The Watch retries receipts through the iPhone
or the iCloud mailbox.

**Conversation** on the talk screen goes on turn after turn without a touch: talk, wait for the reply, talk again. It
needs the iPhone in reach and [Listen](../../docs/meetings.md) on the server, which writes down what you say (watchOS
has no speech recognizer). The microphone stays on until you press End, start a meeting, leave the talk or are told goodbye,
and what you were saying then is still sent, with its reply only written. It stays on for at
most five minutes in which nobody speaks, the wait for a reply included. A turn ends after a second and a half of quiet. Talk over a reply and it holds
its breath: if your voice goes on, or what was heard is not the reply's own words, the reply stops and yours is the next
turn; otherwise it goes on from where it was. "Stop" or "basta" alone only stops it. What you say while the instance is
still thinking is not taken. The turns are decided in SHAFTKit's `Watch/WatchVoiceTurn.swift` from sound levels, so they
are tested without a microphone; `watchOS/WatchVoiceAudio.swift` records and plays through one engine for the system's
echo cancellation. With the wrist down watchOS may refuse the way to the iPhone, so what you say is kept until its words
are back (`Watch/WatchVoiceUpload.swift`): the watch taps your wrist, asks again every two seconds and when it is raised,
and takes all you say meanwhile as one turn, up to 100 seconds. It taps again and says so when nothing more fits. A break
in the sound, or a call, keeps what you had said too. **Dictate** is the single turn with the watch's own dictation.

To send messages away from your iPhone, turn on **Apple Watch without iPhone** in the Mac app's Server settings.
Keep SHAFT open on the paired Mac and sign in to the same iCloud account on the Mac and Apple Watch. After enabling
it, open SHAFT on your iPhone with the Watch nearby so it can share the mailbox key. The Watch sends sealed
requests through your private iCloud database. The Mac app picks them up, talks to the server and writes back
sealed answers. The Watch retries unconfirmed uploads when SHAFT opens again, using the original request date.
With the wrist raised, the Watch polls every two seconds for two minutes, then every ten seconds until fifteen minutes
have passed. With the wrist lowered, it checks every fifteen seconds for the first two minutes, then every minute.
Raise your wrist to check again without interrupting an upload or check already in progress. An open voice conversation
waiting for a reply keeps the faster schedule. Dictated turns and checks for their replies continue every minute after
fifteen minutes for up to 24 hours.
If you grant notification permission, a completed dictated reply can show the alert “SHAFT replied”.
Opening a chat or refreshing the instance list
does not send an alert. The Mac refuses requests over an hour old. It leaves records for other keys alone
until they are seven days old.

For a signed build, enable CloudKit for the Mac and Watch App IDs, share the `iCloud.<bundle-prefix>.shaft`
container between them, and enable push for the Watch App ID. In the production container, deploy the `Item`
record type with `kind` (queryable string), `keyID` (string), `created` (date), and `sealed` (bytes).

**Record Meeting** uses the watch microphone, even with no iPhone connection. The watch keeps the recording
until the iPhone app confirms it saved it. The iPhone then uploads it to the paired server.
[Record on Apple Watch](../../docs/meetings.md#record-on-apple-watch).

The iPhone Air simulator is paired with an Apple Watch simulator (`xcrun simctl list pairs`). The iOS build embeds the
watch app; install it on both and launch the iPhone app first. The watch's dictation sheet can't be scripted, so a Debug
build takes the first turn from `SHAFT_WATCH_SAY` (through simctl, `SIMCTL_CHILD_SHAFT_WATCH_SAY`): it opens the first
instance and sends that text as if dictated; `SHAFT_WATCH_OPEN=1` opens the first instance without sending anything.
`SHAFT_WATCH_RECORD=<seconds>` opens Meetings and starts recording through the same path as **Record**.
It stops after that many seconds. Use `0` to leave it recording. The simulators do not carry `transferFile`, so a
recording stays on the simulated watch: the hand-over to the iPhone needs real devices.

```bash
# Working directory: apps/shaft/, after the iOS simulator build above; the iPhone app paired with the fixture server
APP=build/ios-sim/Build/Products/Debug-iphonesimulator/SHAFT.app
xcrun simctl install <iphone-udid> "$APP" && xcrun simctl install <watch-udid> "$APP/Watch/SHAFT.app"
xcrun simctl launch <iphone-udid> "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$APP/Info.plist")"
SIMCTL_CHILD_SHAFT_WATCH_SAY="How did October close?" \
  xcrun simctl launch <watch-udid> "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$APP/Watch/SHAFT.app/Info.plist")"
xcrun simctl io <watch-udid> screenshot /tmp/watch.png
```

## Interaction log

Use the app's `Button`, `Toggle`, `Picker` and `Link` as usual. They record their use automatically when logging
is on. Add `.uxScreen("name")` to each new screen, using a fixed lowercase name.

Never pass runtime text to the log or wrap it in `LocalizedStringKey`. Use a source literal for the catalog key.
`UXSourceTests` checks that app code uses the logging controls and supplies source-defined keys and screen names.

## Tests

```bash
# Working directory: repository root
cd apps/shaft/Packages/SHAFTKit
swift test                                   # or: xcodebuild test -scheme SHAFTKit -destination 'platform=macOS'
```

The fixture tests decode every `*.json` in the server's `supervisor/tests/app_api_fixtures/`, or in
`$SHAFT_APP_API_FIXTURES` when it is set. Each one is matched to its model by its keys and must decode with
every non-null field kept, so a new fixture needs no test code, and a field the server adds that the Kit does not
read fails the test.

The Mac app's own tests (`macOSTests/`, no window needed):

```bash
# Working directory: apps/shaft/
xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-macOS -destination 'platform=macOS' \
  -derivedDataPath build/dd CODE_SIGNING_ALLOWED=NO test
```

## Sign and install on your own devices

Xcode Run installs the apps directly, development-signed. For TestFlight or App Store distribution, see
[Release to the App Store](#release-to-the-app-store).

1. In Xcode → Settings → Accounts, sign in with your own Apple Developer account.
   Set its team and your bundle prefix in `Signing.local.yml`, then regenerate the project.
   The team id is the `OU` of the Apple Development certificate, not the id in the certificate's name.
2. Open `SHAFT.xcodeproj`. Automatic signing registers the two App IDs with Push Notifications and Keychain Sharing on
   the first signed build.
3. **iPhone or iPad:** connect it once by cable, trust the Mac, turn on Developer Mode (Settings → Privacy & Security),
   then pick the `SHAFT-iOS` scheme and the device and Run. From the terminal:

   ```bash
   # Working directory: apps/shaft/
   xcodebuild -project SHAFT.xcodeproj -scheme SHAFT-iOS -destination 'platform=iOS,name=<device name>' \
     -derivedDataPath build/dd -allowProvisioningUpdates build
   xcrun devicectl device install app --device <device name or id> \
     build/dd/Build/Products/Debug-iphoneos/SHAFT.app
   ```

4. **Mac:** pick the `SHAFT-macOS` scheme and Run, or build it as above with `-destination 'platform=macOS'` and open
   `build/dd/Build/Products/Debug/SHAFT.app`.

### The pairing credential

The apps and their extensions share one Keychain item (the server URL and the device's bearer), in the access group
`$(DEVELOPMENT_TEAM).$(SHAFT_BUNDLE_PREFIX).shaft`. `project.yml` builds the group from `DEVELOPMENT_TEAM` once
(`SHAFT_KEYCHAIN_GROUP`) and writes it both into each target's `keychain-access-groups` entitlement and into its
Info.plist as `SHAFTKeychainAccessGroup`, which SHAFTKit reads. A target without the key refuses to start rather than
keep the credential where the extension cannot read it.

On the first iOS app launch after installation, the app deletes any pairing left in the Keychain before opening its
session. An app-only UserDefaults flag keeps later launches paired; notification extensions never run this check.
The first launch after updating an older version without the flag also requires pairing again. On macOS, deleting
the app normally keeps its preferences as well as its Keychain item, so this install check is not applied there.

### Pair

On the Mac: `shaft web pair --name iphone-app` prints a link that works once, for 10 minutes. Paste it into the app
(Universal Clipboard carries it from the Mac). The app takes the server's address from the link and keeps the bearer
in the Keychain. `shaft web status` lists the device; `shaft web unpair <device>` revokes it, and the app then shows
its pairing screen again. The Mac app pairs with the SHAFT installed on the same Mac without a link (above, "The setup
wizard in a dev run"); its pasted-link pairing is the wizard's "Connect to an existing SHAFT".

### Push

**Settings → Notifications → When messages wait** controls holding, quiet hours, the daily summary time,
the daily limit per instance, and the window for grouping repeat topics. If the summary time falls during quiet hours,
SHAFT sends it when they end. The settings apply across devices
paired to the same server. The pane shows which services need to restart after a change. See
[notification timing](../../docs/integrations.md#where-an-instance-reaches-you-shaft-channel-) for what still gets through.

- An Xcode build is development-signed, so its push token belongs to the APNs sandbox. The app reads `aps-environment`
  from its embedded provisioning profile and registers its token with `env` `sandbox` (`production` for a build with
  no profile or a production one), `topic` its bundle id, at every launch. Registration also sends `time_sensitive`
  (`enabled`, `disabled` or `unsupported` on macOS) and registers again when that setting changes on return to the app.
- `SHAFT-iOS` carries `com.apple.developer.usernotifications.time-sensitive` for urgent alerts requested in chat. The iOS
  App ID and its App Store provisioning profile must carry it too (`Scripts/release-ios.sh` refuses profiles without it).
- Create your own APNs authentication key for your Apple Developer team. The server needs `SHAFT_APNS_KEY_ID`, `SHAFT_APNS_TEAM_ID=<your-team-id>`, `SHAFT_APNS_TOPIC=<your-bundle-prefix>.shaft`
  and the key at `.supervisor/web/apns/AuthKey_<KEYID>.p8` ([configuration.md](../../docs/configuration.md)). Without
  them registration answers `503 push_off`, naming what is missing. Set each value from the repository root
  with `bin/shaft settings set KEY=VALUE`, then restart the web service after active work finishes.
  Use the same team as `Signing.local.yml` and the app's expanded bundle identifier for the topic.
  These are settings in `supervisor/apns.py`; the server does not read the XcodeGen signing file.
- The notification service extension uses the shared credential to fetch the body from `/app/v1/push/latest`.
  When the push names an event, the extension asks for that event. If the event is unavailable or the fetch
  fails, the title shows alone. Older servers without event IDs use the latest matching event.
- The simulator receives remote pushes too (Xcode 14+ on Apple silicon), so the iOS extension can be tried there.

## Release a signed build

`Scripts/release-mac.sh` makes the Mac app's download, a Developer ID signed, notarized, stapled
`build/release/SHAFT-<version>.dmg` (with an Applications shortcut), and its signed update feed,
`build/release/appcast.xml`. It uploads nothing.

One-time setup, with your paid Apple Developer team:

1. A **Developer ID Application** certificate in your login keychain (Xcode → Settings → Accounts → Manage
   Certificates → + → Developer ID Application). `security find-identity -v -p codesigning` must list it.
2. Use a **Team App Store Connect API key** with the Developer role or higher for notarization. In App Store
   Connect, go to Users and Access → Integrations → Team Keys. You can use the same key with `release-ios.sh`.

   For an interactive release, you can use `--notary-profile shaft-notary` instead. A profile saved by
   `notarytool store-credentials` in the default keychain is unreadable while the Mac's screen is locked.
   `notarytool` then reports the profile as missing. Use the API key for unattended releases.
   To create the profile, run this command and enter an app-specific password from account.apple.com
   (Sign-In and Security) when prompted.

   ```bash
   xcrun notarytool store-credentials shaft-notary --apple-id '<your Apple ID>' --team-id '<TEAMID>'
   ```

3. **Provisioning profiles.** A Developer ID app that uses push (`com.apple.developer.aps-environment`) or a
   team keychain group needs a provisioning profile that grants it, for the app and both extensions
   (`<prefix>.shaft`, `<prefix>.shaft.NotificationService` and `<prefix>.shaft.ShareExtension`). In the developer
   portal, enable Push Notifications for the app and Keychain Sharing for all three App IDs. The script lets Xcode
   create and embed the Developer ID profiles at export (`-allowProvisioningUpdates`, using the account signed in to Xcode). The entitlement's
   value is the build setting `SHAFT_APS_ENVIRONMENT` in `project.yml`: `development` for every everyday build (Release
   included, signed with your Apple Development identity), and the release script passes
   `SHAFT_APS_ENVIRONMENT=production` for its archive. It checks the exported bundles and fails if a profile is missing,
   the app's does not grant production push, or the signed app's `aps-environment` is not `production`.
   Xcode can't add the iCloud container to its own Developer ID profile without a signed-in account: create manually
   managed Developer ID profiles for the app, `NotificationService` and `ShareExtension` (portal or App Store Connect
   API), install them, and the script signs with them.
4. **Update signing key.** Run Sparkle's `generate_keys` once. It comes with the Sparkle package: after any build
   it is in the derived data's `SourcePackages/artifacts/sparkle/Sparkle/bin/` (`release-mac.sh` uses
   `build/release/dd/SourcePackages/artifacts/sparkle/Sparkle/bin/`). It stores the EdDSA private key in the login
   keychain, service `https://sparkle-project.org`, account `ed25519`. Set its public half as `SHAFT_UPDATE_KEY` in
   `project.yml`; it goes into every shipped app for good. Back up the private key with `generate_keys -x <file>`
   into a password manager, then delete the file. Never put the private key in the repository or send it anywhere.
   Losing it means updates can only be shipped by rotating the key with a Developer ID-signed DMG from the same
   team. Sparkle allows changing the key or the code signature, never both at once. On a new Mac, import the backup
   with `generate_keys -f <file>`, then delete the file.

Then, from a clean checkout on a release tag:

```bash
# Working directory: apps/shaft/
Scripts/release-mac.sh --api-key-path '<path to AuthKey_<KEYID>.p8>' \
  --api-key-id '<KEYID>' --api-issuer '<ISSUER UUID>'
```

Pass one notarization credential. Use `--api-key-path PATH --api-key-id ID --api-issuer ID` together,
or pass `--notary-profile NAME`.

Other options include `--team TEAMID` (default `DEVELOPMENT_TEAM` in `Signing.local.yml`), `--out DIR` (default `build/release`),
`--feed-url URL` (default `https://dgrassi1984.github.io/shaft-app/appcast.xml`; baked into the shipped app, so never
change it for released apps), `--download-base URL` (default for a tagged build:
`https://dgrassi1984.github.io/shaft-app/`; required for an untagged trial), `--allow-untagged` (a trial build from a commit that is not a `v*` tag), `--dry-run` (checks the
local preconditions and prints the plan without signing or contacting Apple), `--self-test` (checks the script's
entitlement readers, URL rules and appcast writer on synthetic data; signs nothing). Both URL options accept `https`, or `http` to `127.0.0.1`
or `localhost` only, for a local test. It stops at the first failed step, and when Apple rejects the notarization it
prints the submission id and `notarytool log`.

The script refuses to sign when the keychain key's public half differs from the app's `SUPublicEDKey`. It checks
the exported app's update settings and the Developer ID signatures of Sparkle's helpers. After stapling, it
EdDSA-signs the DMG and writes `build/release/appcast.xml`, a single-item feed; both are signed and verified.
The Mac app's update window shows the release tag's notes inline and links to the GitHub release.
On success it prints the DMG's path and SHA-256, and the feed's path.

Per release:

1. Copy `build/release/SHAFT-<version>.dmg` and the signed `build/release/appcast.xml` into `shaft-app/` in the
   public `dgrassi1984/dgrassi1984.github.io` Pages checkout. Keep the DMG's exact name.
2. Review and push the site repository. The DMG and feed are served at `https://dgrassi1984.github.io/shaft-app/`.
   Never edit `appcast.xml` by hand: it is signed, and installed apps refuse a modified feed.
3. The `shaft` repository stays private. Optionally attach the DMG to the tag's GitHub release as an archive copy.

**Test an update locally.** Make two trial builds from two commits, A older and B newer, each with
`--allow-untagged --feed-url http://127.0.0.1:<port>/appcast.xml --download-base http://127.0.0.1:<port>/ --out <dir>`,
choosing a port nothing else listens on (`lsof -nP -iTCP:<port> -sTCP:LISTEN` prints nothing): both URLs are
baked into the builds and the signed feed. Use a separate output directory for each. Serve B's DMG and
`appcast.xml` from one folder with `python3 -m http.server <port> --bind 127.0.0.1`. Copy A's app somewhere other than `/Applications`, open it, and
choose **Check for Updates…**. With the app closed, `defaults delete <bundle id> SULastCheckTime` makes a scheduled
check due at the next launch. Everyday builds, not from `release-mac.sh`, carry no feed and never check.

## Release to the App Store

The iPhone/iPad app, its Share, notification, and MeetingWidgets extensions, and its embedded Apple Watch app ship together.
The Mac app stays outside the Store: its setup wizard runs tools and writes the server installation without App
Sandbox. Its Developer ID distribution remains [Release a signed build](#release-a-signed-build).

One-time setup, with a paid Apple Developer team:

1. Set the team and bundle prefix in `Signing.local.yml`. Register explicit App IDs for `<prefix>.shaft`,
   `<prefix>.shaft.ShareExtension`, `<prefix>.shaft.NotificationService`, `<prefix>.shaft.MeetingWidgets`,
   and `<prefix>.shaft.watchkitapp`.
   Enable Push Notifications, Time Sensitive Notifications, and [CarPlay voice-based conversation](iOS/CarPlay/README.md#the-entitlement) for the iOS
   App ID. Use provisioning profiles that include both CarPlay and Time Sensitive Notifications. Enable Keychain Sharing for the app and its iOS extensions.
2. Create the iOS app record in App Store Connect with the app's bundle ID.
3. Sign in to Xcode → Settings → Accounts. Automatic signing creates the Apple Distribution certificate and
   provisioning profiles with `-allowProvisioningUpdates`; the account needs permission to manage them.

From a clean checkout on a release tag:

```bash
# Working directory: apps/shaft/
Scripts/release-ios.sh
# Export, verify, then upload using the account signed in to Xcode:
Scripts/release-ios.sh --out build/app-store-upload --upload
```

The script archives Release with production APNs, then exports `build/release-ios/export/SHAFT.ipa` by default.
It checks all five bundles for matching version and build numbers and for the absence of `NSAllowsLocalNetworking`.
It requires privacy manifests for the iOS app, ShareExtension, NotificationService, and the Watch app.
It also checks the iOS app's signed production push entitlement and exempt-encryption declaration.
It prints the IPA path. With `--upload`, it first verifies a local export,
then exports the same archive with destination `upload`. App Store Connect still processes and validates the upload.

Options: `--team TEAMID`, `--out DIR` (choose a fresh export directory), `--allow-untagged` (allows an untagged or dirty
trial build), `--manual-signing` (manual export signing), `--dry-run` (preconditions and printed commands without
signing or Apple requests), and `--self-test`
(synthetic plist checks). To authenticate with an App Store Connect API key instead of the Xcode account, pass
`--api-key-path PATH --api-key-id ID --api-issuer ID` together. No password is passed to the script.

Archiving uses automatic signing. Export also uses automatic signing by default. Use `--manual-signing` when your API
key lacks access to cloud-managed distribution certificates. Register an App ID for every archived app and extension,
including each new extension.
Create a manually managed App Store provisioning profile for each App ID with your Apple Distribution certificate
in the Apple Developer portal or through the App Store Connect API. Install the profiles in
`~/Library/Developer/Xcode/UserData/Provisioning Profiles/`. The script selects the matching profile with the latest
expiration date for each bundle. Xcode-managed profiles are ineligible for manual export.
With `--dry-run`, the script prints the selected profiles if the archive already exists.

Listing material is in [AppStore/README.md](AppStore/README.md).

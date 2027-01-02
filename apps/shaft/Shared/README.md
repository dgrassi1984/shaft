# Shared: the chat both apps draw

The SwiftUI views and view models of the iPhone, iPad and Mac apps, over SHAFTKit's
stores. The session forwards badge confirmations to `AppModel.setBadge`, independently of these views.
Everything here compiles for iOS and macOS; what differs per platform sits behind small seams.

| Folder | What |
|---|---|
| `Design/` | tokens and `Appearance.swift`: the per-device appearance choices (theme, reading text size, typeface, reading width, message spacing) and `ReadingStyle`, which every view that draws reading content holds. `LoadState.swift`: what a page says while its data loads (`LoadPending`, `LoadUpdating`, `LoadWarnings` with Try Again). Each read behind a page keeps a `ReadState` (SHAFTKit): a page says it is empty only when the server has answered and the last read did not fail; rows restored from the disk are shown but are not an answer, and a cancelled read is neither an answer nor a failure |
| `Root/` | `SessionRoot` (startup error, pairing, or the paired app with the instances store in the environment), `PairingView`, `InstancesList` and its rows (an instance, its open threads, From *instance*, New thread), `ChatSelection`, `MeetingsRow` (recording, processing and waiting counts) |
| `Settings/` | `SettingsView` (the app's Settings: a sidebar of panes, General, Appearance, Notifications, Instances, Server, Server keys on the Mac and This device, with search; a wide iPad shows the selected pane beside the list; General and Appearance only before pairing), `AppearancePane` (a live preview, theme thumbnails, text size, typeface, message spacing, reading width on iPad and Mac, and Restore defaults when a setting differs from its default), `InstanceSettingsView` (server settings for one instance), `ServerSection` (API restart and scheduler drain, shared with app settings through `session.store.services`; on the Mac also Update server and Use SHAFT from iPhone, iPad or Android: `PhoneAccessRows.swift`, which adds Tailscale to a local-only install), and `UpdateServer.swift` (the Mac's Update server rows, and `NeedsNewerServer`, shown in place of the session when the server is older than the app needs: docs/app-api.md §19) |
| `Chat/` | `ChatScreen` (header, feed, composer, sheets; the long-poll while visible and active; watching only while uncovered; seen marks while shown, `away`, seen, the new-reply announcement, drops), `ChatScreenModel` (sheets, focus requests, message actions, a send asked for by a menu), `ChatShell` (Documents, Artifacts and Cycles beside the chat), the sheets (Select text, a thumb's reason, earlier chats), `ArchivedChatView` (an earlier chat pushed over the current one) |
| `Cards/` | Pinned Markdown cards in the chat's top inset. The Mac and regular-width iPad open the newest newly seen card. Compact layouts start with chips. Each device remembers the expanded card and the revisions it has shown per chat. The card actions copy, select a passage, quote or open a linked note. The chat status offers Undo after a close, and Closed cards in ⋯ reopens cards later. |
| `Feed/` | `FeedView` (pinned to the bottom until scrolled up, Latest and New below in the fade above the composer, worked out from SHAFTKit's `FeedEnd`, Show the N earlier messages), a view per item kind (§4.4) and per row after them (live reply, queued, pending feedback and edits, not sent) |
| `Composer/` | quote cards with their answers, attachment chips, the field, Send or Stop, and a "More ways to send" chevron beside Send once there is text or other draft content (Queue after reply / Next cycle); these choices also stay in + and, on iOS, a long press on Send; **+** → **Folder…** shares new folders read-only and inserts their `shared/<label>/` references. On iPhone, iPad and remote Mac pairings, choose an existing share or enter a path on the server Mac; on iPhone and iPad, **+** → **Take Photo** shoots a photo with the camera and attaches it to the draft |
| `Documents/` | the panel (folders, sort, new document, Download… on a document's row: right-click or long-press, a leading swipe on a phone), a document (rendered, threads, overwritten lines, Select text with Reply and Comment — on the Mac its text also selects in place, with 💬 Comment and 🎙 (a comment that opens dictating) beside the selection — Print…, Download…, Delete), `DocumentPrinter.swift` (Print… lays the document out in the pop out's editor, read mode and light, in a web view that never shows, then opens the system's print panel; on the Mac also File → Print…, ⌘P, when no printable artifact is in front; a dev run with `SHAFT_DEV_SAVE_DIR` prints it to a PDF there), `DocumentSaver.swift` (Download saves the document's bytes where the operator picks: the save panel, Files), `DocumentStatus.swift` (a write's answer or a download under way, over the page's foot), the editor (no Save step: autosave merged with the instance's writes, `DocumentAutosaver`), comments, `CommentHighlight.swift` and `DocumentMarkdown.swift` |
| `Artifacts/` | `ArtifactsPanel` lists interactive pages and slides under `notes/artifacts/` (app-api.md §10.7–10.10). `ArtifactWebView` blocks network loads and confirms external links. Pages report selected text through `shaftSelection` and read or save choices through `shaftState`. After a trusted click or key press, `shaftPropose` can open a native review sheet. The operator can edit the words and send them to the instance from that sheet. Decks use `shaftDeck` for state, requested images, slide navigation and comments on slide objects. Changes reach an open deck without reloading it. `ArtifactWindow` presents slides full screen on Mac and can open a second window for speaker notes. The iPhone and iPad presenter hides the system overlays and keeps the display awake. |
| `Work/` | `WorkScreen` shows Waiting for you and Meetings to name or file (both use `WaitingItemRow`), In progress (live work first), Stuck (with failing routines via `JobRow`), Scheduled, Delivered (7 days), Routines, and Own upkeep. Login rows open the instance's Keys settings. SSH rows open Access, where the operator reviews the host. A live row opens `WorkDetailView` when it has a work ID or `WorkCycleDetailView` while it has none. The 404 fallback shows waiting items, meetings to name or file, open promises (`PromiseRow`), and routines. Work shows cached rows while it updates and waits for every source in scope before showing an empty state. `WorkSidebarRow` shows a spinner while the sidebar first loads and a badge for a positive count of items instances wait on. Due reminders appear in Reminders. |
| `Meetings/` | `MeetingsBrowser` shows the list, metadata, Speakers and transcript. A requested meeting scrolls to the unnamed voices once the transcript loads. Speakers and the list menu offer Leave Unnamed, with Undo in Speakers and Undo Leave Unnamed in the menu. Undoing shows the voices as needing names again and returns the meeting to Meetings to name or file for naming only if it became ready in the last 7 days. Successful meeting mutations refresh sidebar counts. |
| `Cycles/` | `SidePanel` is one bar for the whole side panel (the Documents / Artifacts / Cycles picker and ✕ on every page) over the chosen panel, and owns the documents', artifacts' and cycles' stores, so an open artifact survives a segment switch and the Documents and Artifacts segments follow operator-wide "changed" marks (`PageMarks`, `marksPageRead`). Each current chat remembers its open artifact on this device. It reopens beside the chat where there is room, or appears when the Artifacts panel is opened. `CyclesPanel` shows Next, filtered server days and earlier pages; `CycleDetailView` separates plans, actions, claims, judge verdicts and what remains |
| `Markdown/` | MarkdownUI with SHAFT's theme (tables that scroll, task lists, code with language, Copy and syntax colours), the operator's own text, Markdown as rendered text |
| `Mail/` | received email cards, the thread preview sheet, and the isolated view of each message |
| `Attachments/` | thumbnails, file chips and Download All (`FileViews.swift`); `AttachmentZip.swift` downloads the files in a message as one zip; `FilePreviewView.swift` presents a Markdown file as a read-only page drawn as a document is, any other in a sheet with `QLPreviewView` on macOS and Quick Look on iOS; files coming in from Photos, the camera on iPhone and iPad (`CameraCapture.swift`), a paste or a drop |
| `Platform/` | the text seams: the field of a reply outside the composer (`ReplyField`) and, for iOS, the composer's field and selectable text (`TextViews.swift`), a message's text (`MessageText.swift`) |
| `Support/` | times, the clipboard, announcements, small view helpers |
| `Voice/` | voice mode: `VoiceScreen` (its model, the iPhone's full-screen cover and the Mac's panel where the composer was) and `VoiceControls`; `VoiceCamera` (iOS photo attachments with pinch zoom and flash); `VoiceSetup` (this device's voice preferences, permissions, the speech model, the session from the engine's parts, the Debug hooks); `VoicePicker` (a voice per language, with Preview); `VoiceReporter` (this device's voices, for the instance's `propose_voice`). The engine itself is in SHAFTKit's `Voice/` |

Voice mode sends after a pause of 1.5 seconds by default. Tap **Send** to send sooner, or turn off
**Send when I pause** to send by hand. Talking over a reply stops it and starts the next turn. A cough or another sound
that is no word pauses the voice, which goes on from the same point after 0.6 seconds of quiet (0.3 where Apple's
on-device sound classifier hears a cough, a sneeze or a laugh); while the instance is still thinking or writing, it
changes nothing. A single word other than "no", "wait" and the like keeps the voice silent until the transcriber confirms
it, or the classifier is certain it was such a sound. On the Watch the reply waits, however long the sound, until its
words are known. Co-work does not pause: such sounds no longer stop it. To add something without stopping it, tap
**Add** or begin with "add" ("aggiungi" in Italian): the speech waits while you talk and then goes on, and the instance
reads your words at its next step, or answers them right after the reply.

## Threads

On a server with topic threads an instance has several open chats, each its own conversation, plus a From *instance*
feed of what it sent from its cycles. Open threads line up with the instance row and a rail in the state column groups them. The list shows each thread's title, state and unread status. It also offers New thread. A thread's row has Rename… in its context menu, and the chat's ⋯ has Rename thread… and Close thread. The selection
is a `ChatSelection` (instance, and a `ChatRef` or nil for its default), resolved by
`InstancesStore.resolve`. Selecting an instance opens its From feed, or its current chat on a server without threads.
A link to an ended thread opens it as a read-only earlier chat. Each conversation has its own `ChatStore`, draft
and unsent messages (SHAFTKit keys them by thread), so nothing typed in one thread shows in another. The header shows
the thread's title after the name, and New thread (it ends nothing) replaces New chat. The From feed has its own
conversation with Send now, Queue after reply, and Next cycle. Next cycle written in a thread carries the thread's id
(`cid`): the note shows in that thread,
and the answer its cycle writes later comes there too, marked **⏾ from its cycle** beside "sent you a message". An
answer for a thread that had ended by then comes to From with **re: «title»** beside its heading, which opens that
earlier chat. A notification opens the thread it names. A server before threads answers `404` for
`/app/v1/threads/<n>`: that instance keeps its one chat and New chat, as before, and is not asked again this session.

If the initial chat list cannot load, the chat area shows the error, Retry and Settings on all three devices.
The store keeps trying every few seconds while active; Retry restarts that loop immediately. Settings offers General and Appearance before pairing; This device has Unpair
and "Forget the pairing here only" when the server cannot be reached.

In a current chat, "Settings for <name>" is first in ⋯ and also in the title's model/spend popover. It opens a
sheet on every platform; while it is open the chat is covered for read tracking. Archived chats omit both entries.
The sheet has General, Model, Usage, Standing orders, Urgent alerts, Voice, Access, Keys and Server panes. Watches appears when the server offers watch settings.
The Mac shows the panes in a sidebar and remembers the last one shown. The form reads values and choices from `InstanceSettingsStore`. Text edits save on submit, focus loss and disappearance.
Successful saves show the server's value; refused saves preserve the draft. Pausing asks first; empty cloud cap
removes the instance override, so the default cap still applies. Loading, load errors and older servers each have an explicit state.
Urgent alerts lists alerts in force with their event, watched phrases, what you asked, expiry and send count, offers Cancel with confirmation, lists ended alerts below, shows a Focus note when no paired iPhone reports Time Sensitive Notifications enabled, and asks to update an older server on 404.
In iOS Settings → Notifications (`NotificationPermissionRow`), when notifications are allowed and Time Sensitive Notifications are off, **Allow Time Sensitive Notifications** opens SHAFT's notification settings with a line on Settings → Focus; the same offer appears once on iPhone/iPad right after notifications are allowed at first launch or pairing.

In Access, add or stop sharing folders on the server Mac. New shares are read-only. On servers that support it, the
operator confirms before allowing changes to files in a shared folder. Each appears as `shared/<label>/` from the next
run. If a folder stays read-only after the operator allows changes, the reason appears under its path.
Next to Tailnet hosts, SSH hosts lets the operator verify host keys, copy public keys, test connections, choose
whether commands need approval, and view run history. The Mac setup wizard also offers Add Host.
For each signed-in Google account, choose mail labels or the whole mailbox, drafts, calendars and event write access,
Drive reach, and Google Chat. Under **Signal and WhatsApp**, grant every conversation or search for individual
conversations. The operator gives any required reader permissions on the Mac that runs SHAFT. Messenger access is
read-only. Revoking a grant deletes the instance's downloaded messenger files. The **Signal and WhatsApp** watch
controls whether new messages in granted conversations leave an inbox note or also wake the instance.

`SessionRoot` asks `GET /app/v1/version` once per paired store (`InstancesStore.checkCompatibility`); a server below
`ServerCompatibility.minimumServerAPI` (0: one without the route is api 0 and keeps working; only the Mac setup wizard
needs `setupServerAPI`, 1) gets `NeedsNewerServer` instead of the chat (Check
again, and again whenever the app comes to the front). On the Mac, Settings → Server also has Update server when the
app is paired with this Mac's own install (`MacSetup.updater`: a loopback pairing and `~/SHAFT`), and only once
`/version`'s loopback `project` confirms that checkout. On appear it runs `shaft deploy --check --json` and offers the
newer release first. If there is no newer release, it offers to finish any unfinished deploy. When the server is down,
the last confirmed checkout can still be checked locally for an unfinished deploy. After a deploy fails, Try again
checks for a new offer and uses the earlier offer if the check fails. The app runs `shaft deploy <tag> --json`
locally and shows a row per step and "Reconnecting…" while the web service restarts. If the services step waits
for an open conversation, Retry runs `--services-only`. Closing Settings leaves `ServerUpdater` running.

Both settings screens show the Services section in the Server pane (`ServerSection`) using the paired session's shared `ServicesStore`, including in the Mac
Settings scene, which does not inherit the main window's store environment. API restarts ask first and retain the
server's busy refusal; scheduler drains show their waiting list and Cancel. After `drained`, polling waits up to 90 seconds
for a new PID; an unconfirmed result retains tracking for a later refresh. A screen leaving calls `stop()` only
for a scheduler watch and only when no API restart is running, because `stop()` cancels all watchers. If both are
running, both watches continue until completion or another settings screen closes without an API restart running.

**Restart Server** in the Server pane and What's new uses the same `InstancesStore.serverRestarter`. It keeps running
when either view closes. The app polls `GET /app/v1/server/restart` for up to 90 seconds, looking for success
from a new web PID or a reported failure. What's new reloads its notes on success and shows when a scheduler
drain is still pending. On the Mac, a server missing the restart route falls back to local service commands
only when its loopback pairing reports the installer's checkout. When the notes route is missing, What's new
shows the Mac updater if available and reloads the notes after a successful update.

## Platform seams

- **Text** (`Platform/TextViews.swift` for iOS, `../macOS/MacTextViews.swift` for the Mac): `ComposerTextView` (the
  composer's field with the PWA's key rules and paste of pictures and files: a `UITextView` with key commands; an
  `NSTextView`) and `SelectableTextView` (Select text, whose selection's menu has ↩ Reply / + Quote and Comment).
- **A message's text** (`Platform/MessageText.swift`): `MessageMarkdown` and `MessageOperatorText`. iOS draws them with
  MarkdownUI and selects through the long-press menu's Select text; the Mac draws them in an `NSTextView` that selects
  in place (`../macOS/MessageTextView.swift`), with its right-click menu drawn from the `messageMenu` the
  `messageMenu(_:)` modifier puts in the environment. On the Mac a quote's new card takes the keyboard
  (`ChatScreenModel.quote`), as on a computer in the web. Open pinned cards use the same `MessageMarkdown` seam and
  have their own long-press menu on iOS.
- **Documents beside the chat** (`Chat/ChatShell.swift`): a shell puts `ChatShell` in the environment of its chat
  column and `.documentsInspector(shell, store:)` on its split view, outside the chat's navigation stack. A phone sets
  `sheetsDocuments`, so documents open in a system sheet instead of the inspector. The chat stops watching while the sheet covers it, but keeps polling while visible and active.
- **Seen** (`ChatScreen.markSeen`): the chat is marked seen while it is watched (its window shows it and nothing covers
  it) and the end of the newest item is on screen, however tall the item is. On the Mac a window shown beside another
  app's window in front counts: what is on screen has been seen. Failed seen requests retry after 2, 4, 8, 16, then 30
  seconds, capped at 30 seconds, using the current feed version; retries cancel when that end leaves the screen, or the
  chat is covered or no longer shown. The Mac gives the chat a `scenePhase` that is active while the window shows it
  (`MacPresence`: visible, not hidden, minimized or fully covered).
- **Menus**: `ChatScreenModel.sendRequest` (a send in a mode, through the composer's own send) and
  `confirmingNewChat` and `confirmingEnd`.
- **Pointer and keyboard on a computer** (macOS only): `HoverActions` (`Feed/FeedItemViews.swift`), Copy, Reply and
  New Thread From Here after a message's thumbs while the pointer is over it; Return in a card's answer sends, and the
  keyboard then moves to the main field (`Composer/ComposerView.swift`).
- **Size**: the shell's width rules (`horizontalSizeClass` is gone from `ChatScreen`),
  `sheetFrame()` (a sheet's size on the Mac), `iconMenu()` (a composer menu drawn as its icon on the Mac).
- **Clipboard**: `Clipboard.copy`.

## Artifacts

Choose **Print…** in **Artifact actions** to print the page or deck shown. On Mac, use **File → Print…** (⌘P) or the pop-out’s Print button.
The **Download** menu in Artifact actions and the Mac toolbar offers **PDF…** and **Web Page (HTML)…**. PDF saves what
Print would print as a PDF named after the artifact, with no print panel (`DeckHost.downloadPDF`, the save panel or Files).
Web Page saves the assembled artifact as `<slug>.html`. The Mac also offers **File → Download PDF…**. A dev run with
`SHAFT_DEV_SAVE_DIR` writes downloads to that folder.

**Print Text Size** (50%–200%, beside Print… in a document's and a page's menu, in the pop-out's Zoom menu and in
**File** on the Mac) sets the size of the text on paper for documents and pages, printed or saved as PDF, as the zoom
does on screen; the device remembers it (`PrintTextSize`). A document is laid out at it (the editor's zoom); a page
gets a print-media zoom on its root for the length of the print, so the page on screen never changes. Slides fit the
page and ignore it. The Mac print panel's own Scale is not offered: WebKit does not lay a page out again when it
changes under an open panel, and prints blank pages.

The text size in Appearance scales artifact pages in the panel, the pop-out and full screen. **Zoom In**, **Zoom Out**
and **Actual Size** (⌘+, ⌘-, ⌘0) change one page on top of it, and the device remembers it (`ArtifactZoom`). Slides fit
their window and are not zoomed. On an iPhone the zoom needs the page to name a viewport (`<meta name="viewport">`).

`ArtifactsPanel` offers **Delete…** in a row's context menu and an open artifact's **Artifact actions** menu
when the server advertises deletion and the chat is current. On iPhone and iPad the row also has a trailing
**Delete** swipe action. After confirmation and a successful deletion, the panel returns to the list if that
artifact was open, clears the deck context, and forgets the artifact in every saved chat selection for that
instance. The sidebar takes the pins returned by the server.

## Cycles

The header opens Documents, Artifacts or Cycles in the same inspector on iPad and Mac, or sheet on iPhone. Tapping the open
panel's header button closes it; the other button switches panels. Document links select Documents, including when
Cycles is open. The Mac Documents command uses the same selection behavior.

Cycles creates its store per instance. It refreshes when opened, when the app returns to the foreground, and on
pull-to-refresh, without a timer. Days retain the server's date strings; timestamps use `Stamp`. Queue due text
stays as written, and UTC-midnight due dates display as dates in UTC. Claims are plain text; verdicts use the design
system's pill. Missing, unreadable and loading states have separate lines. Projects (open ones with their health
against deadline and budgets, then closed ones with their evidence) sit collapsed above Goals. Goals, improvement plans, and sleep or
reflection content use `MessageMarkdown`, the chat's own message text, so on the Mac they select in place with ↩ Reply.

On servers that support cycle feedback, the list and detail show thumbs for every cycle kind. Thumbs up saves
immediately. Thumbs down opens the panel's reason sheet, where you can send it, keep it, or cancel. Tap a lit
thumb to clear the rating. **Send…** opens the reason sheet for a kept rating. Sent ratings show the time and go
to the instance's inbox for its next cycle.

Use **Back** from a cycle or **Its plans** to return to the Cycles list. You can select text on either page.
**Select text** opens the full passage for copying or quoting in the chat. The quote names the cycle or plans it came from.

Write feedback at the bottom of either page to send it to the instance's inbox for its next cycle.
On Mac, Return adds a line and Cmd-Return sends while the field has focus. Drafts stay in memory when you return to
the list and reopen the same page. The status line shows what the server said. If the send fails, the draft stays
in the field. Archived chats allow copying.

The paired app keeps discardable instance, thread, unread and idle feed responses in its origin-specific cache.
Cached lists and chats draw while the server is reached. Chat revisions are checked before the cached feed can trigger
seen or outbox updates. Entries are pruned on startup and removed when pairing ends.

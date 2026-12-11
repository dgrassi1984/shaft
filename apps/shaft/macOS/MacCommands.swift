import AppKit
import SHAFTKit
import SwiftUI

/// The menu bar's commands: File → New Message and New Thread (New Chat on a server before threads); a Chat menu with Stop, End,
/// Queue after reply, Next cycle, Dictate (the composer's 🎙, ⇧⌘D), Talk (voice mode, ⇧⌘T), Documents, Earlier chats, the next and previous chat
/// (Option-↓/↑) and Reload. Each acts on the chat on display and is off when it cannot (an earlier chat, nothing to
/// send, no reply to stop, voice mode off for the instance).
struct MacCommands: Commands {
    let state: MacState
    /// What the menus may do now. Menu commands are not redrawn when observable state they read changes, so the
    /// window publishes this snapshot (`MacMenu.publish`) and the commands observe it.
    @ObservedObject var menu: MacMenu
    @FocusedValue(\.printableArtifact) private var printableArtifact
    @FocusedValue(\.zoomableArtifact) private var zoomableArtifact

    private var screen: ChatScreenModel? { state.currentScreen }
    private var now: MacMenu.Snapshot { menu.snapshot }

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("New Message") { state.focusComposer() }
                .keyboardShortcut("n")
                .disabled(!now.current)
            // A thread more ends nothing, so it asks nothing; New Chat ends the open chat first, so it asks.
            if now.threads {
                Button("New Thread") { state.newThread() }
                    .keyboardShortcut("n", modifiers: [.command, .shift])
                    .disabled(!now.current)
            } else {
                Button("New Chat…") { screen?.confirmingNewChat = true }
                    .keyboardShortcut("n", modifiers: [.command, .shift])
                    .disabled(!now.canClear)
            }
        }
        CommandGroup(replacing: .printItem) {
            Button(String(localized: "Print…", table: "Deck")) { printableArtifact?.print() }
                .keyboardShortcut("p")
                .disabled(printableArtifact == nil)
        }
        CommandMenu("Chat") {
            Button("Stop the Reply") { if let chat = screen?.chat { Task { await chat.stopReply() } } }
                .keyboardShortcut(".")
                .disabled(!now.canStop)
            Button("End the Conversation") { screen?.askToEnd() }
                .keyboardShortcut("e", modifiers: [.command, .shift])
                .disabled(!now.canEnd)
            Divider()
            // ⌘↩ queues while a reply runs and sends now when idle (the server's `queue`), as the field's ⌘-Return.
            Button(now.replying ? "Queue After Reply" : "Send") {
                screen?.sendRequest = .queue
            }
            .keyboardShortcut(.return)
            .disabled(!now.canSend)
            // Next cycle is only ever a deliberate choice: no shortcut, as Enter and Cmd-Enter never do it.
            Button("Send for the Next Cycle") { screen?.sendRequest = .background }
                .disabled(!now.canSend)
            Divider()
            // The composer's 🎙: dictation into the field starts, or stops when on. "Dictate" is what the scripted
            // driver's `menu Dictate` picks.
            Button("Dictate") { screen?.dictateRequest += 1 }
                .keyboardShortcut("d", modifiers: [.command, .shift])
                .disabled(!now.canDictate)
            // The voice panel in the chat window. "Talk" is what the scripted driver's `menu Talk` picks.
            Button("Talk") { screen?.showVoice = true }
                .keyboardShortcut("t", modifiers: [.command, .shift])
                .disabled(!now.canTalk)
            Button("Documents") { state.screen?.togglePanel(.documents) }
                .keyboardShortcut("d", modifiers: [.command, .option])
                .disabled(!now.chat)
            Button("Artifacts") { state.screen?.togglePanel(.artifacts) }
                .keyboardShortcut("a", modifiers: [.command, .option])
                .disabled(!now.chat)
            Button("Earlier Chats…") { state.screen?.showEarlierChats = true }
                .keyboardShortcut("y", modifiers: [.command, .shift])
                .disabled(!now.chat)
            Divider()
            Button("Next Chat") { state.step(1) }
                .keyboardShortcut(.downArrow, modifiers: .option)
                .disabled(!now.instances)
            Button("Previous Chat") { state.step(-1) }
                .keyboardShortcut(.upArrow, modifiers: .option)
                .disabled(!now.instances)
            Divider()
            Button("Next Instance") { state.stepInstance(1) }
                .keyboardShortcut(.downArrow, modifiers: [.option, .shift])
                .disabled(!now.instances)
            Button("Previous Instance") { state.stepInstance(-1) }
                .keyboardShortcut(.upArrow, modifiers: [.option, .shift])
                .disabled(!now.instances)
            Button(now.threadPinned ? "Unpin Thread" : "Pin Thread") { state.togglePinThread() }
                .disabled(!now.canPin)
            Button("Move Thread Up") { state.moveThread(-1) }
                .keyboardShortcut(.upArrow, modifiers: [.option, .command])
                .disabled(!now.canMoveUp)
            Button("Move Thread Down") { state.moveThread(1) }
                .keyboardShortcut(.downArrow, modifiers: [.option, .command])
                .disabled(!now.canMoveDown)
            Button("Move Thread to Top") { state.moveThread(nil) }
                .disabled(!now.canMoveUp)
            Button("Sort Threads by Last Update") { state.sortThreadsByUpdate() }
                .disabled(!now.canSortByUpdate)
            Divider()
            Button("Reload") { state.reload() }
                .keyboardShortcut("r")
                .disabled(!now.paired)
        }
        CommandGroup(after: .sidebar) {
            ArtifactZoomButtons(page: zoomableArtifact)
            Divider()
            if now.hasContacts {
                Button("Show Contacts") { state.show(.contacts) }
            }
        }
        SidebarCommands()
        InspectorCommands()
    }
}

/// What the menu commands may do, published by the window as it changes.
@MainActor
final class MacMenu: ObservableObject {
    struct Snapshot: Equatable {
        /// A chat is shown (current or earlier) / the current one.
        var chat = false
        var current = false
        var canStop = false
        var canEnd = false
        var canClear = false
        /// The instance shown has threads (a server with them): New Thread in place of New Chat.
        var threads = false
        /// The composer holds something to send (and shows: the voice panel takes its place).
        var canSend = false
        /// The composer shows for the current chat (the voice panel takes its place): Dictate.
        var canDictate = false
        /// Voice mode is on for the current chat's instance.
        var canTalk = false
        var replying = false
        var instances = false
        var paired = false
        var hasContacts = false
        var selectedThread: String? = nil
        /// The thread on screen can be pinned or unpinned now (a pin change of its list is not under way).
        var canPin = false
        var threadPinned = false
        /// The thread on screen can move up / down among the unpinned threads (not pinned, no upcoming event).
        var canMoveUp = false
        var canMoveDown = false
        /// The instance's unpinned threads are in hand order: Sort by Last Update goes back.
        var canSortByUpdate = false
    }

    @Published private(set) var snapshot = Snapshot()

    /// The snapshot of the window's state now (read in a view's body, so the view follows each part of it).
    static func snapshot(_ state: MacState, hasContacts: Bool = false) -> Snapshot {
        let screen = state.currentScreen
        let content = screen?.chat.content
        let selectedThread: String?
        if case .thread(let id) = state.selection?.ref { selectedThread = id } else { selectedThread = nil }
        let list = state.selection.flatMap { state.store?.threads($0.instance) }
        let row = selectedThread.flatMap { id in list?.threads.first { $0.id == id } }
        let moving = state.selection.map { state.store?.moving.contains($0.instance) == true } ?? false
        return Snapshot(chat: state.screen != nil, current: screen != nil, canStop: content?.canStop == true,
                        canEnd: content?.canEnd == true, canClear: content?.canClear == true,
                        threads: state.selection.map { state.store?.threads($0.instance) != nil } ?? false,
                        canSend: screen.map { !$0.chat.draft.isEmpty && !$0.showVoice } ?? false,
                        canDictate: screen.map { !$0.showVoice } ?? false,
                        canTalk: screen.map { state.store?.row($0.instance)?.voiceMode == "on" } ?? false,
                        replying: screen?.chat.feed?.reply != nil,
                        instances: !(state.store?.instances.isEmpty ?? true), paired: state.store != nil,
                        hasContacts: hasContacts, selectedThread: selectedThread,
                        canPin: !moving && row != nil, threadPinned: row?.isPinned == true,
                        canMoveUp: !moving && row.flatMap { list?.move($0.id, by: -1) } != nil,
                        canMoveDown: !moving && row.flatMap { list?.move($0.id, by: 1) } != nil,
                        canSortByUpdate: !moving && list?.isHandOrdered == true)
    }

    func publish(_ snapshot: Snapshot) {
        guard self.snapshot != snapshot else { return }
        self.snapshot = snapshot
        Self.refreshItems()
    }

    static func refreshItems() {
        // SwiftUI redraws the commands at once but brings the menu bar's items up to date only as a menu opens:
        // until then a key equivalent (⌘., ⌥↓) found its item as it was, off. Do now what opening them does.
        DispatchQueue.main.async {
            for item in NSApp.mainMenu?.items ?? [] {
                guard let menu = item.submenu else { continue }
                menu.delegate?.menuNeedsUpdate?(menu)
                menu.update()
            }
        }
    }
}

extension FocusedValues {
    @Entry var printableArtifact: DeckHost?
    @Entry var zoomableArtifact: ArtifactZoom.Page?
}

extension View {
    func focusedArtifact(_ deck: DeckHost?, zoom: ArtifactZoom.Page?) -> some View {
        focusedSceneValue(\.printableArtifact, deck)
            .focusedSceneValue(\.zoomableArtifact, zoom)
            .onChange(of: zoom.map(ArtifactZoom.shared.factor)) { MacMenu.refreshItems() }
            .onChange(of: deck.map(ObjectIdentifier.init), initial: true) { MacMenu.refreshItems() }
            .onDisappear { MacMenu.refreshItems() }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
                MacMenu.refreshItems()
            }
    }
}

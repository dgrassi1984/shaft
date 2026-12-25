import AppKit
import SHAFTKit
import SwiftUI

/// The menu bar's commands: File → New Message and New Thread (New Chat on a server before threads); a Chat menu with Stop, End,
/// Queue after reply, Next cycle, Dictate (the composer's 🎙, ⇧⌘D), Talk (voice mode, ⌥⌘T), Documents, Archived threads, the next and previous chat
/// (Option-↓/↑) and Reload. Each acts on the chat on display and is off when it cannot (an earlier chat, nothing to
/// send, no reply to stop, voice mode off for the instance).
struct MacCommands: Commands {
    let state: MacState
    /// What the menus may do now. Menu commands are not redrawn when observable state they read changes, so the
    /// window publishes this snapshot (`MacMenu.publish`) and the commands observe it.
    @ObservedObject var menu: MacMenu
    @ObservedObject private var artifact = ArtifactMenu.shared
    @ObservedObject private var document = DocumentPrintMenu.shared
    @AppStorage(ThreadListStyle.storageKey) private var styleRaw = ThreadListStyle.groups.rawValue
    private var finder: FindMenu { FindMenu.shared }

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
            // The key window's artifact, else the document it shows (`DocumentPrintMenu`).
            Button(String(localized: "Print…", table: "Deck")) {
                if artifact.current?.printable == true { artifact.current?.deck.print() } else { document.current?() }
            }
            .keyboardShortcut("p")
            .disabled(artifact.current?.printable != true && document.current == nil)
            Button(String(localized: "Download PDF…", table: "Deck")) {
                if let shown = artifact.current { shown.deck.downloadPDF(shown.saver) }
            }
            .disabled(artifact.current?.printable != true)
            PrintTextSizePicker()
        }
        // Edit → Find, for the document or artifact in the key window (`FindMenu`, `PageFind`). Never off: SwiftUI
        // left these items off after a page came while the menu was closed, so ⌘F did nothing; with no page they do
        // nothing.
        CommandGroup(after: .textEditing) {
            Menu(String(localized: "Find")) {
                Button(String(localized: "Find…")) { finder.current?.open() }
                    .keyboardShortcut("f")
                Button(String(localized: "Find Next")) { finder.current?.next() }
                    .keyboardShortcut("g")
                Button(String(localized: "Find Previous")) { finder.current?.previous() }
                    .keyboardShortcut("g", modifiers: [.command, .shift])
            }
        }
        CommandMenu("Chat") {
            Button("Stop the Reply") { if let chat = screen?.chat { Task { await chat.stopReply() } } }
                .keyboardShortcut(".")
                .disabled(!now.canStop)
            Button { screen?.askToEnd() } label: { Label("Archive Thread", systemImage: "archivebox") }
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
            if now.canChooseModel {
                Button("Model…") { screen?.modelRequest += 1 }
            }
            // The voice panel in the chat window. "Talk" is what the scripted driver's `menu Talk` picks. ⇧⌘T, its key
            // before tabs, reopens the last tab closed, as in every browser.
            Button("Talk") { screen?.showVoice = true }
                .keyboardShortcut("t", modifiers: [.command, .option])
                .disabled(!now.canTalk)
            Button("Documents") { state.screen?.togglePanel(.documents) }
                .keyboardShortcut("d", modifiers: [.command, .option])
                .disabled(!now.chat)
            Button("Artifacts") { state.screen?.togglePanel(.artifacts) }
                .keyboardShortcut("a", modifiers: [.command, .option])
                .disabled(!now.chat)
            Button { state.screen?.showEarlierChats = true } label: { Label("Archived threads…", systemImage: "tray.full") }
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
            Toggle("Threads by Latest Message", isOn: Binding(
                get: { ThreadListStyle.stored(styleRaw) == .latest },
                set: { styleRaw = ($0 ? ThreadListStyle.latest : .groups).rawValue }
            ))
            .disabled(!now.instances)
            Divider()
            Button("Reload") { state.reload() }
                .keyboardShortcut("r")
                .disabled(!now.paired)
        }
        // ⌘W, ⌘1…⌘9 and ⌃Tab are taken before the menus (`MacState.takesTabKey`): ⌘W still closes a window without tabs.
        CommandMenu("Tab") {
            Button("New Tab…") { state.tabs.picking = true }
                .keyboardShortcut("t")
                .disabled(!now.paired)
            Button("Open Thread in New Tab") { if let chosen = state.selection { state.openInTab(chosen) } }
                .disabled(!now.canTabThread)
            Button("Reopen Closed Tab") { state.reopenTab() }
                .keyboardShortcut("t", modifiers: [.command, .shift])
                .disabled(!now.canReopenTab)
            Divider()
            Button("Close Tab") { if let tab = state.tabs.target { state.tabs.close(tab.id) } }
                .disabled(!now.tab)
            Button(now.tabPinned ? "Unpin Tab" : "Pin Tab") {
                if let tab = state.tabs.target { state.tabs.model.setPinned(tab.id, !tab.pinned) }
            }
            .disabled(!now.tab)
            Button("Move Tab to New Window") { if let tab = state.tabs.target { state.popOut(tab.id) } }
                .disabled(!now.canPopOut)
            Button(now.split ? "Close Split View" : "Show Beside Chat") {
                if state.tabs.splitShown { state.tabs.model.unsplit() }
                else if let tab = state.tabs.target { state.tabs.model.split(tab.id, side: state.tabs.model.besideSide) }
            }
            .keyboardShortcut("\\", modifiers: [.command, .option])
            .disabled(!now.tab)
            Divider()
            Button("Show Next Tab") { state.tabs.model.step(1) }
                .keyboardShortcut(.tab, modifiers: .control)
                .disabled(!now.tabs)
            Button("Show Previous Tab") { state.tabs.model.step(-1) }
                .keyboardShortcut(.tab, modifiers: [.control, .shift])
                .disabled(!now.tabs)
        }
        CommandGroup(after: .sidebar) {
            ArtifactZoomButtons(page: artifact.current?.page, factor: artifact.current?.zoom ?? 1)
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
        var canChooseModel = false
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
        /// The window has tabs beside the chat's / one the tab commands act on, pinned or not / the split view shows.
        var tabs = false
        var tab = false
        var tabPinned = false
        var split = false
        var canReopenTab = false
        /// The first tab shows a thread, which can have a tab of its own / the tab in use can have a window.
        var canTabThread = false
        var canPopOut = false
    }

    @Published private(set) var snapshot = Snapshot()

    /// The snapshot of the window's state now (read in a view's body, so the view follows each part of it).
    static func snapshot(_ state: MacState, hasContacts: Bool, styleRaw: String, hiddenRaw: String,
                         cowork: CoworkToday) -> Snapshot {
        let screen = state.currentScreen
        let content = screen?.chat.content
        // The thread commands act on the thread on screen: none while Meetings or a pinned page covers the chat (they
        // moved or pinned the hidden chat's thread).
        let shown = state.sidebarPlace == .chat ? state.shownSelection : nil
        let selectedThread: String?
        if case .thread(let id) = shown?.ref { selectedThread = id } else { selectedThread = nil }
        let list = shown.flatMap { state.store?.threads($0.instance) }
        let row = selectedThread.flatMap { id in list?.threads.first { $0.id == id } }
        let sections = list.map { ThreadGroups.shown($0, raw: hiddenRaw, styleRaw: styleRaw, cowork: cowork) }
        let moving = state.shownSelection.map { state.store?.moving.contains($0.instance) == true } ?? false
        return Snapshot(chat: state.screen != nil, current: screen != nil, canStop: content?.canStop == true,
                        canEnd: content?.canEnd == true, canClear: content?.canClear == true,
                        threads: state.shownSelection.map { state.store?.threads($0.instance) != nil } ?? false,
                        canSend: screen.map { (!$0.chat.draft.isEmpty || FieldDictation.hasPendingAudio(in: $0.chat)) && !$0.showVoice } ?? false,
                        canDictate: screen.map { !$0.showVoice } ?? false,
                        canChooseModel: content?.canReopen != nil && screen?.showVoice == false,
                        canTalk: screen.map { state.store?.row($0.instance)?.voiceMode == "on" } ?? false,
                        replying: screen?.chat.feed?.reply != nil,
                        instances: !(state.store?.instances.isEmpty ?? true), paired: state.store != nil,
                        hasContacts: hasContacts, selectedThread: selectedThread,
                        canPin: !moving && row != nil, threadPinned: row?.isPinned == true,
                        canMoveUp: !moving && row.flatMap { sections?.move($0.id, by: -1) } != nil,
                        canMoveDown: !moving && row.flatMap { sections?.move($0.id, by: 1) } != nil,
                        canSortByUpdate: ThreadListStyle.stored(styleRaw) == .groups && !moving && list?.isHandOrdered == true,
                        tabs: !state.tabs.model.tabs.isEmpty, tab: state.tabs.target != nil,
                        tabPinned: state.tabs.target?.pinned == true, split: state.tabs.splitShown,
                        canReopenTab: state.tabs.model.canReopen,
                        canTabThread: state.screen === state.shell.screen && selectedThread != nil,
                        canPopOut: state.tabs.target?.content.hasWindow == true)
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

/// The artifact that File → Print… and the zoom commands act on: the one the key window shows. A FocusedValue did not
/// reach the menu while the app was not in front, so each window says what it shows and the menu follows.
@MainActor
final class ArtifactMenu: ObservableObject {
    struct Shown: Equatable {
        let deck: DeckHost
        let printable: Bool
        let saver: DocumentSaver
        let page: ArtifactZoom.Page?
        let zoom: Double

        static func == (a: Self, b: Self) -> Bool {
            a.deck === b.deck && a.printable == b.printable && a.saver === b.saver && a.page == b.page && a.zoom == b.zoom
        }
    }

    static let shared = ArtifactMenu()
    @Published private(set) var current: Shown?
    private var windows: [ObjectIdentifier: Shown] = [:]
    private var observers: [any NSObjectProtocol] = []

    private init() {
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.didResignKeyNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { _ in
                // Once AppKit has settled which window is the key one.
                Task { @MainActor in ArtifactMenu.shared.update() }
            })
        }
    }

    func show(_ shown: Shown?, in window: NSWindow) {
        windows[ObjectIdentifier(window)] = shown
        update()
    }

    /// `deck` left `window`: what took its place there, if anything, stays.
    func leave(_ deck: DeckHost, window: NSWindow) {
        guard windows[ObjectIdentifier(window)]?.deck === deck else { return }
        show(nil, in: window)
    }

    private func update() {
        let window = NSApp.keyWindow ?? NSApp.orderedWindows.first { $0.isVisible && $0.canBecomeMain }
        let shown = window.flatMap { windows[ObjectIdentifier($0)] }
        guard shown != current else { return }
        current = shown
        MacMenu.refreshItems()
    }
}

/// Tells the menu bar which artifact this window shows.
private struct MenuArtifact: ViewModifier {
    let shown: ArtifactMenu.Shown
    @State private var window: NSWindow?
    @Environment(\.pageChrome) private var chrome

    func body(content: Content) -> some View {
        content
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                if chrome != .hidden { ArtifactMenu.shared.show(shown, in: found) }
            })
            .onChange(of: shown) { if let window, chrome != .hidden { ArtifactMenu.shared.show(shown, in: window) } }
            .onChange(of: chrome) {
                guard let window else { return }
                if chrome == .hidden { ArtifactMenu.shared.leave(shown.deck, window: window) }
                else { ArtifactMenu.shared.show(shown, in: window) }
            }
            .onDisappear { if let window { ArtifactMenu.shared.leave(shown.deck, window: window) } }
    }
}

extension View {
    func menuArtifact(_ deck: DeckHost, printable: Bool, saver: DocumentSaver, zoom page: ArtifactZoom.Page?) -> some View {
        modifier(MenuArtifact(shown: .init(deck: deck, printable: printable, saver: saver, page: page,
                                           zoom: page.map(ArtifactZoom.shared.factor) ?? 1)))
    }
}

/// What File → Print… prints when the key window shows no printable artifact: the document it shows, if any. Each
/// window says what it shows, as `ArtifactMenu`; a page leaving clears only its own entry, so the document that took
/// its place in the same window stays.
@MainActor
final class DocumentPrintMenu: ObservableObject {
    static let shared = DocumentPrintMenu()
    @Published private(set) var current: (() -> Void)?
    private var windows: [ObjectIdentifier: (page: UUID, action: () -> Void)] = [:]
    private var observers: [any NSObjectProtocol] = []

    private init() {
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.didResignKeyNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { _ in
                Task { @MainActor in DocumentPrintMenu.shared.update() }
            })
        }
    }

    func set(_ action: (() -> Void)?, page: UUID, in window: NSWindow) {
        let key = ObjectIdentifier(window)
        if let action { windows[key] = (page, action) }
        else if windows[key]?.page == page { windows[key] = nil }
        update()
    }

    private func update() {
        let window = NSApp.keyWindow ?? NSApp.orderedWindows.first { $0.isVisible && $0.canBecomeMain }
        let action = window.flatMap { windows[ObjectIdentifier($0)]?.action }
        if action == nil, current == nil { return }
        current = action
        MacMenu.refreshItems()
    }
}

/// Tells the menu bar that this window shows a document Print… can print (nil: none now).
private struct MenuDocumentPrint: ViewModifier {
    let action: (() -> Void)?
    @State private var window: NSWindow?
    @State private var page = UUID()

    func body(content: Content) -> some View {
        content
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                DocumentPrintMenu.shared.set(action, page: page, in: found)
            })
            .onChange(of: action != nil) { if let window { DocumentPrintMenu.shared.set(action, page: page, in: window) } }
            .onDisappear { if let window { DocumentPrintMenu.shared.set(nil, page: page, in: window) } }
    }
}

extension View {
    func menuDocumentPrint(_ action: (() -> Void)?) -> some View { modifier(MenuDocumentPrint(action: action)) }
}

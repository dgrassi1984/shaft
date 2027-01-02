import AppKit
import Observation
import SHAFTKit
import SwiftUI

/// The Mac window's state, which the menu commands share with it: the chat shown (and the screen drawing it, through
/// the shell), the store, and how to bring the window back once closed.
@MainActor
@Observable
final class MacState {
    let presence = MacPresence()
    /// What the detail pane shows: the chat chosen, Meetings or Reminders.
    var workVisit = WorkVisit()
    var place: SidebarPlace = .chat {
        didSet {
            contactOpen = place.keeping(contact: contactOpen, chosen: false)
            tabs.model.select(nil)               // chosen to be seen, whichever tab was on screen
        }
    }
    /// The contact whose conversation is pushed over Contacts, held by the detail's stack (`SidebarPlace.keeping`).
    var contactOpen: String?
    /// The instance whose chat is shown, and which of its conversations (nil: its default, `InstancesStore.resolve`).
    var selection: ChatSelection?
    /// Earlier chats pushed over the current one.
    var path: [ArchivedRoute] = []
    /// The chat screen on display (current or earlier) and the documents beside it.
    let shell = ChatShell()
    /// The window's tabs. The first, the chat's own, shows `place`.
    let tabs = TabWorkspace()
    /// The paired store, while the window shows it.
    var store: InstancesStore?
    /// What the menu commands may do now.
    let menu = MacMenu()
    @ObservationIgnored var openWindow: OpenWindowAction?
    #if DEBUG
    let contactsDevRequest = ContactsDevRequest()
    let workDevRequest = WorkDevRequest()
    @ObservationIgnored var openDevSettings: OpenSettingsAction?
    #endif

    /// The screen of the chat on display; none while Meetings, Reminders or a tab alone show (the shell keeps the last
    /// chat's, and the menu's chat commands acted on that hidden chat: review 2026-11-30).
    var screen: ChatScreenModel? {
        if tabs.model.current?.content.thread != nil { return activeShell.screen }
        return place == .chat && tabs.model.homeVisible ? shell.screen : nil
    }

    /// The current chat's screen, not an earlier chat's: what sending, Stop and End act on.
    var currentScreen: ChatScreenModel? {
        guard let screen, !screen.archived else { return nil }
        return screen
    }

    /// A pinned artifact or document, or one a pop out window links to, in its tab (PinnedPage).
    func openPage(_ pin: SidebarPin) {
        let page = store?.pins.first { $0.id == pin.id } ?? pin
        let content = TabPageContent(page)
        let title = page.title == content.pin?.title
            ? tabs.model.tabs.first { $0.id == content.id }?.title ?? page.title
            : page.title
        openTab(content, title: title)
        bringForward()
    }

    func open(_ name: String) {
        open(ChatSelection(name))
    }

    /// Show `chosen`: an instance's default conversation, or one thread of it. `showing: false` only chooses it (the
    /// chat restored at launch), leaving Meetings or Reminders on screen when a notification opened one.
    func open(_ chosen: ChatSelection, showing: Bool = true) {
        path.removeAll { $0.shows(chosen) }          // reopened from the sidebar with its archived page still up
        // A thread that has a tab shows there: going to it twice would put the same conversation on screen twice.
        if showing, let content = TabPageContent(chosen), tabs.model.tabs.contains(where: { $0.id == content.id }) {
            SidebarDisclosure.set(chosen.instance, expanded: true)
            tabs.model.select(content.id)
            return
        }
        if selection != chosen || (showing && place != .chat) { path.removeAll() }
        if showing { place = .chat }
        SidebarDisclosure.set(chosen.instance, expanded: true)
        selection = store.map { ChatSelection.settled(chosen.instance, $0.resolve(chosen)) } ?? chosen
        UserDefaults.standard.set(chosen.instance, forKey: "chat.last")
    }

    /// Walk the same visible order the sidebar draws.
    func step(_ by: Int) {
        guard let store else { return }
        let cowork = SidebarCowork.today()
        let top = SidebarCowork.rows(in: store, today: cowork).map(\.selection)
        var rows = top
        for row in store.instances {
            rows.append(ChatSelection(row.name, store.defaultRef(row.name)))
            if SidebarDisclosure.expanded(row.name), let list = store.threads(row.name) {
                rows += ThreadGroupFolding.visible(row.name, ThreadGroups.shown(list, cowork: cowork))
                    .map { ChatSelection(row.name, .thread($0.id)) }
            }
        }
        guard !rows.isEmpty else { return }
        let current = sidebarPlace == .chat || top.isEmpty ? shownSelection : nil
        let index = current.flatMap { chosen in
            rows.firstIndex(of: chosen) ?? rows.firstIndex(of: ChatSelection(chosen.instance, store.defaultRef(chosen.instance)))
        } ?? (by > 0 ? -1 : 0)
        open(rows[(index + by + rows.count) % rows.count])
    }

    func stepInstance(_ by: Int) {
        guard let store, !store.instances.isEmpty else { return }
        let names = store.instances.map(\.name)
        let index = shownSelection.flatMap { chosen in names.firstIndex(of: chosen.instance) } ?? (by > 0 ? -1 : 0)
        open(names[(index + by + names.count) % names.count])
    }

    /// Pin Thread / Unpin Thread: the thread on screen to the top of its instance's threads, or back among the others.
    func togglePinThread() {
        guard let store, let chosen = shownSelection, case .thread(let id) = chosen.ref,
              let row = store.threads(chosen.instance)?.threads.first(where: { $0.id == id }) else { return }
        Task { await store.setThreadPin(chosen.instance, id: id, pinned: !row.isPinned) }
    }

    /// Move Thread Up / Down (⌥⌘↑/↓) / to Top: the thread on screen among its instance's unpinned threads.
    func moveThread(_ offset: Int?) {
        guard let store, let chosen = shownSelection, case .thread(let id) = chosen.ref,
              let list = store.threads(chosen.instance),
              let move = ThreadGroups.shown(list, cowork: SidebarCowork.today()).move(id, by: offset) else { return }
        Task { await store.moveThread(chosen.instance, id: move.id, after: move.after) }
    }

    /// Sort Threads by Last Update: the shown instance's unpinned threads leave the hand order.
    func sortThreadsByUpdate() {
        guard ThreadListStyle.stored() == .groups, let store, let name = shownSelection?.instance else { return }
        Task { await store.sortThreadsByUpdate(name) }
    }

    /// New Thread (⇧⌘N on a server with threads): one more beside the instance's others, shown once started.
    func newThread() {
        guard let store, let name = shownSelection?.instance else { return }
        Task {
            await store.newThread(name) { self.open(ChatSelection(name, $0)) }
        }
    }

    /// `cid`: the conversation the document was opened from; its thread's tab takes the quote, when it has one.
    func replyFromDocument(_ text: String, path document: String, instance: String, cid: String? = nil,
                           store: InstancesStore) {
        // The thread's own chat, whether or not its tab has been shown since launch.
        if let cid, let tab = tabs.model.tabs.first(where: { $0.content == .chat(instance: instance, cid: cid) }),
           case let chat = store.chat(instance, store.resolve(instance, .thread(cid))), !chat.isEarlier,
           chat.content?.archived != true {
            guard store.addDocumentQuote(text, path: document, instance: instance, visible: chat) != nil else { return }
            tabs.model.select(tab.id)
            tabs.shells[tab.id]?.screen?.focusQuoteRequest = chat.draft.quotes.indices.last
            return bringForward()
        }
        // The chat in the first tab, also while the document's own tab hides it.
        let shown = path.isEmpty && place == .chat && shell.screen?.archived == false ? shell.screen : nil
        let visible = shown.flatMap { screen in
            selection?.instance == screen.instance && selection?.ref == screen.chat.ref ? screen : nil
        }
        guard let ref = store.addDocumentQuote(text, path: document, instance: instance, visible: visible?.chat)
        else { return }
        if let visible, visible.instance == instance, visible.chat.ref == ref {
            tabs.model.select(nil)
            visible.focusQuoteRequest = visible.chat.draft.quotes.indices.last
        } else {
            path.removeAll()
            open(ChatSelection(instance, ref))
        }
        bringForward()
    }

    /// Focus the composer ("/", New message).
    func focusComposer() {
        guard let screen = currentScreen else { return }
        screen.focusComposerRequest += 1
    }

    /// Reload: the chat list and the shown instance's threads, and the chat's feed asked for again at once.
    func reload() {
        guard let store else { return }
        let name = shownSelection?.instance
        Task {
            await store.refresh()
            if let name { await store.refreshThreads(name) }
        }
        if let chat = screen?.chat, chat.isPolling {
            chat.stop()
            chat.start()
        }
    }

    /// Show Meetings or Reminders in the window's detail pane, the window brought to the front (a notification about
    /// one, the Meeting menu's Show Meetings).
    func show(_ place: SidebarPlace) {
        if place != .chat { path.removeAll() }
        contactOpen = place.keeping(contact: contactOpen, chosen: true)
        reveal(place)
        bringForward()
    }

    /// Meetings in a window of their own, beside a chat (the Meetings row's Open in New Window).
    func openMeetingsWindow() {
        NSApp.activate()
        if let window = NSApp.windows.first(where: { $0.identifier?.rawValue.hasPrefix(MeetingsWindow.windowID) == true }) {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        } else {
            openWindow?(id: MeetingsWindow.windowID)
        }
    }

    /// Bring the window to the front, opening it again when it was closed.
    func bringForward() {
        // A dev run said to be behind other apps stays there: it never takes the operator's screen.
        if MacDevSession.directory != nil, ProcessInfo.processInfo.environment["SHAFT_DEV_PRESENCE"] == "shown" { return }
        NSApp.activate()
        if let window = NSApp.windows.first(where: { $0.identifier?.rawValue.hasPrefix(MacRoot.windowID) == true }) {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        } else {
            openWindow?(id: MacRoot.windowID)
        }
    }
}

/// The Mac window: the instances in the sidebar, the chat, and the chat's documents as an inspector. Before a
/// session, the setup gate (MacSetup): the setup wizard when SHAFT is not installed on this Mac, the pairing with it
/// (no link) when it is, and the pasted-link pairing from the wizard's Welcome.
struct MacRoot: View {
    static let windowID = "main"
    static func isMain(_ window: NSWindow) -> Bool { window.identifier?.rawValue.hasPrefix(windowID) == true }
    /// The window's least: with the sidebar collapsed it holds the chat beside the documents at up to 360 pt
    /// (ChatShell.inspectorMaximum).
    static let minimumWidth: CGFloat = 400 + ChatShell.chatMinimum
    /// The chat column's minimum as the split views take it. They count an open inspector twice (the chat runs under it,
    /// and its width is added again on the way out): what the window must hold is sidebar's minimum + this + 2 ×
    /// inspector, and over the window's width all three columns ran off its edges. So this is the 380 the chat keeps
    /// (ChatShell.chatMinimum) less the inspector's own 320, which leaves the sum at what the columns really take. The
    /// chat keeps its 380 by the sidebar giving way and the inspector's maximum (ChatShell). It must stay a fixed number
    /// (crash of 2026-11-04, below).
    static let splitChatMinimum: CGFloat = ChatShell.chatMinimum - ChatShell.inspectorWidth
    let model: AppModel
    let state: MacState
    let setup: MacSetup
    let recorder: MeetingRecorder
    @Environment(\.openWindow) private var openWindow
    @State private var pendingInvitation: ContactInvitationLink?
    #if DEBUG
    @Environment(\.openSettings) private var openSettings
    #endif

    var body: some View {
        Group {
            if let error = setup.configurationError {
                MarkMessage("SHAFT could not start", message: Text(error)) {
                    Button("Try again") {
                        setup.loadConfiguration()
                        setup.update(model.session)
                    }
                    .buttonStyle(ProminentAction())
                }
            } else if let session = model.session, setup.route == .wizard {
                SetupWizard(setup: setup, session: session)
            } else if let session = model.session, setup.route == .localPairing {
                LocalPairingView(setup: setup, session: session)
            } else {
                SessionRoot(model: model) { session, store in
                    MacChats(session: session, store: store, state: state, recorder: recorder)
                        .task { await VoiceReporter.atLaunch(client: store.client) }
                }
            }
        }
        .environment(model)
        .environment(\.serverUpdater, model.session.flatMap { setup.updater(for: $0) })
        .environment(\.serverRestartFallback, model.session.flatMap { setup.restartFallback(for: $0) })
        .environment(\.phoneAccess, model.session.flatMap { setup.phoneAccess(for: $0) })
        .environment(\.googleRelogin, model.session.flatMap { setup.googleRelogin(for: $0) })
        // The gate decides again when the session opens or changes, and when a pairing comes or goes.
        .onChange(of: model.session.map(ObjectIdentifier.init), initial: true) { setup.update(model.session) }
        .onChange(of: model.session?.store.map(ObjectIdentifier.init)) { setup.update(model.session) }
        .frame(minWidth: Self.minimumWidth, minHeight: 480)
        // The reading surface behind everything, the title bar's area too.
        .containerBackground(Color.canvas, for: .window)
        .background(WindowReader { state.presence.track($0) })
        .onAppear {
            state.presence.recheck()
            state.openWindow = openWindow
            #if DEBUG
            state.openDevSettings = openSettings
            #endif
        }
        .modifier(ContactInvitationPresenter(session: model.session, pending: $pendingInvitation))
        #if DEBUG
        .task {
            if let link = ProcessInfo.processInfo.environment["SHAFT_DEV_CONTACT_LINK"] {
                pendingInvitation = ContactInvitationLink(link)
            }
        }
        #endif
        // shaft://chat/<instance>[/<cid>]: the chat a notification click opens, from a link too.
        .onOpenURL { url in
            UXLog.shared.record(.notice, "link")
            if url.scheme?.lowercased() == "shaft", url.host?.lowercased() == "invite" {
                if let link = ContactInvitationLink(url.absoluteString) { pendingInvitation = link }
                return
            }
            if AppLinks.opensContacts(url) {
                model.openContacts = true
                return
            }
            if let destination = AppLinks.destination(in: url) {
                model.open(destination)
                return
            }
            let target = AppLinks.target(in: url)
            model.notificationTapped(instance: target?.instance, cid: target?.cid)
        }
    }
}

struct MacChats: View {
    let session: SHAFTSession
    let store: InstancesStore
    let state: MacState
    let recorder: MeetingRecorder
    @Environment(AppModel.self) private var model
    @Environment(\.openSettings) private var openSettings
    @Environment(ContactsStore.self) private var contactsStore
    @Environment(MeetingPrompter.self) private var meetingPrompts
    @AppStorage(ThreadListStyle.storageKey) private var styleRaw = ThreadListStyle.groups.rawValue
    @AppStorage(SidebarSections.storageKey) private var hiddenRaw = ""
    @AppStorage(SidebarCowork.storageKey) private var coworkToday = false
    @State private var sidebarNow = Date()
    @State private var contactsVisit = 0
    private var presence: MacPresence { state.presence }
    @State private var closing: PageCloseDelegate?
    @State private var columns = NavigationSplitViewVisibility.automatic
    /// The sidebar made room for the documents, and comes back when they go.
    @State private var sidebarYielded = false
    /// The sidebar's width as last shown: it can be dragged wider than its usual 260.
    @State private var sidebarWidth: CGFloat = 260

    var body: some View {
        @Bindable var state = state
        NavigationSplitView(columnVisibility: $columns) {
            // No chat row is chosen while Meetings or Reminders show: a click on the chat last shown opens it again.
            InstancesList(selection: Binding(get: { state.sidebarPlace == .chat ? state.shownSelection : nil }, set: { chosen in
                              guard let chosen else { return }
                              if LinkWindows.click == .background { state.openInTab(chosen, background: true) }
                              else { state.open(chosen) }
                          }), settings: { openSettings() }, meetings: { state.choose(.meetings) },
                          approvals: { state.choose(.approvals) },
                          work: { state.choose(.work) },
                          unread: { state.choose(.unread) },
                          contacts: { state.choose(.contacts) },
                          calendar: { state.choose(.calendar) },
                          artifacts: { state.choose(.artifacts) },
                          archive: { state.choose(.archive) },
                          reminders: { state.choose(.reminders) }, place: state.sidebarPlace,
                          recordingSince: recorder.recordingStarted,
                          meetingsWindow: { state.openMeetingsWindow() }, openArtifact: { state.openPage($0) },
                          openArchived: { route in
                              // Over the chat on screen, whatever its instance: opening the thread's instance first
                              // dropped the push on iPad (its chat settles a moment later and takes the stack).
                              state.place = .chat
                              state.path.append(route)
                          }, sidebarVisible: columns != .detailOnly, openInTab: { state.openInTab($0) }, openPlaceInTab: { state.openInTab($0) })
                .scrollContentBackground(.hidden)
                .background(Color.elevated.ignoresSafeArea())
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { sidebarWidth = $0 }
                .onGeometryChange(for: CGRect.self) { [sidebarVisible = columns != .detailOnly] in
                    sidebarVisible ? $0.frame(in: .global) : .zero
                } action: { state.tabs.sidebar = $0 }
                .onDisappear { state.tabs.sidebar = .zero }
                .overlay {
                    if state.tabs.drag?.drop == .sidebar {
                        RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                            .fill(Color.brand.opacity(0.14))
                            .strokeBorder(Color.brand, lineWidth: 2)
                            .padding(Design.Space.s8)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .navigationSplitViewColumnWidth(min: ChatShell.sidebarMinimum, ideal: 260, max: 360)
        } detail: {
            TabArea(state: state, store: store, model: model, homeTitle: homeTitle, section: { section($0, inTab: true) }) {
            NavigationStack(path: $state.path) {
                detail
                    // Registered here, not in Contacts: a destination left behind by a screen that went stayed on top.
                    .navigationDestination(item: $state.contactOpen) { id in
                        ContactDestination(id: id, instances: store, isDemo: session.isDemo)
                            .environment(contactsStore)
                    }
                    .navigationDestination(for: ArchivedRoute.self) { route in
                        // The stack's environment does not reach its pushed views: an earlier chat's screen needs the
                        // shell too, or the documents and the menus stay on the current chat's.
                        ArchivedChatView(route: route, openThread: { ref in
                            state.path.removeAll()
                            state.open(ChatSelection(route.instance, ref))
                        }) { state.path.removeAll() }
                            .environment(state.shell)
                            .toolbar(removing: .title)   // the header's own title is the name
                    }
            }
            }
            // A recording in sight over every chat and Reminders; Meetings holds the same controls.
            .safeAreaInset(edge: .top, spacing: 0) {
                VStack(spacing: 0) {
                if !state.tabs.model.tabs.isEmpty {
                    TabStrip(state: state, homeTitle: homeTitle, homeSymbol: homeSymbol)
                }
                if case .recording(let started, let online) = recorder.phase, !state.onScreen(.meetings) {
                    RecordingPill(title: online ? "Recording the call" : "Recording in person", since: started,
                                  paused: recorder.isPaused, open: { state.show(.meetings) }, stop: { Task { await recorder.stop() } })
                } else if let dictation = DictationUnderWay.shared.dictation, !dictation.onShow, let chat = dictation.chat {
                    DictationPill(chat: chat.ref.isFrom ? chat.instance : "\(chat.instance) · \(chat.title ?? "")",
                                  failed: dictation.problem != nil,
                                  refining: dictation.phase == .refining,
                                  open: { state.open(ChatSelection(chat.instance, chat.ref)) },
                                  stop: {
                                      if dictation.phase == .listening {
                                          Task { await dictation.stop(refine: true) }
                                      } else {
                                          dictation.stopNow()
                                      }
                                      dictation.problem = nil
                                  })
                }
                }
            }
            // The frame wraps the stack and its inset so the split view uses the column's own least. Outside the
            // frame, the pill's timer widened at 1:00:00 of a recording and changed the detail's measured width.
            // AppKit's constraints-pass guard ended the app (2026-12-04).
            // The detail also counts the floating sidebar once and the split view adds it again. In a 780 pt window,
            // Meetings made the sidebar hide, come back and hide until the same guard ended the app (2026-12-04).
            .frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
            .environment(state.shell)
            .environment(\.openApprovals, { state.show(.approvals) })
            .environment(\.openWork, { instance in
                state.show(.work)
                state.workVisit.instance = instance
            })
            // The chat long-polls and is marked seen while this window shows it (MacPresence: visible, not hidden,
            // minimized or fully covered, in front or beside another app's window): the scene's own phase says neither.
            .environment(\.scenePhase, presence.phase == .background ? .background : .active)
            .environment(\.chatFrontmost, presence.phase == .active)
            .onChange(of: presence.phase, initial: true) { _, phase in
                if phase == .active { store.retryReceipts() }
            }
            // A column width of its own: left to its content, the chat's minimum moved with what it shows while the
            // documents opened, and each new minimum asked the window for another constraints pass, until AppKit's
            // guard ended the app (crash of 2026-11-04, a document opened from the chat).
            .navigationSplitViewColumnWidth(min: MacRoot.splitChatMinimum, ideal: 700)
        }
        // The documents beside the chat, outside its navigation stack (ChatShell); none beside Meetings or Reminders.
        .documentsInspector(state.activeShell, store: store, isPresented: state.sidebarPlace == .chat && !state.tabs.splitShown
                            ? nil : .constant(false))
        .background(WindowReader { window in
            // The window closes as a quit does: the tabs that hold something are asked first.
            if let window, closing == nil {
                let asks = PageGuard()
                asks.holds = { state.tabs.holds }
                asks.leave = { state.tabs.leaveAll($0) }
                let delegate = PageCloseDelegate(previous: window.delegate, asks: asks, tabs: true)
                closing = delegate
                window.delegate = delegate
            }
            window?.titlebarSeparatorStyle = .none   // the feed fades under the header (spec §2.4), not at a line
        })
        .onChange(of: presence.width) { fitColumns() }
        .onChange(of: sidebarWidth) { fitColumns() }
        .onChange(of: state.screen?.showDocuments ?? false) { _, shown in
            // The chat has one companion: its side panel asked for takes the page's place, and the other way round.
            if shown, state.tabs.splitShown {
                let thread = state.tabs.model.current.flatMap { $0.content.thread == nil ? nil : $0.id }
                state.tabs.model.unsplit()
                if let thread { state.tabs.model.select(thread) }
            }
            fitColumns()
        }
        .modifier(TabReactions(state: state, store: store, follows: followsTabs, fitColumns: fitColumns))
        .onChange(of: state.place) { _, place in
            // Whatever set it (the sidebar, a notification, a menu): an earlier chat pushed over the last one goes.
            if place != .chat { state.path.removeAll() }
            fitColumns()
        }
        .onChange(of: state.onScreen(.reminders)) { _, shown in
            if !shown {
                model.openReminder = nil
                model.openReminderSnooze = nil
            }
        }
        .onChange(of: columns) { sidebarAsked() }
        .onAppear {
            state.store = store
            state.tabs.adopt(store.client.credential.baseURL)
            presence.recheck()                   // a window opened again is the same window, its views kept
            fitColumns()
            restore()
        }
        .onDisappear {
            Task { await FieldDictation.stopAny() }          // unpaired: its chats and the capsule are gone
            if state.store === store { state.store = nil }
            state.contactOpen = nil                          // a contact of this pairing, not of the next one
            state.menu.publish(MacMenu.Snapshot())
        }
        .modifier(SidebarDayUpdates(now: $sidebarNow))
        .onChange(of: MacMenu.snapshot(state, hasContacts: contactsStore.hasConversations, styleRaw: styleRaw,
                                      hiddenRaw: hiddenRaw, cowork: SidebarCowork.today(enabled: coworkToday, now: sidebarNow)),
                  initial: true) {
            _, now in state.menu.publish(now)
        }
        .onChange(of: styleRaw) { MacMenu.refreshItems() }
        .onChange(of: store.instances.map(\.name) + store.paused.map(\.name)) {
            restore()
            guard store.loaded else { return }
            state.tabs.model.keepInstances(Set(store.instances.map(\.name) + store.paused.map(\.name)))
        }
        .onChange(of: model.openChat) { restore() }
        // Threads read: the default named by its thread, an ended thread given way.
        .onChange(of: store.threadStates) { settle() }
        // A server without an archive: its row went from the sidebar, and its screen goes with it.
        .onChange(of: store.loaded && !store.hasArchive, initial: true) { _, missing in
            if missing { state.leave(.archive) }
        }
        // A notification about a reminder or a meeting shows it here (AppDelegate brings the window forward).
        .onChange(of: model.openContacts, initial: true) { _, requested in
            guard requested else { return }
            contactsVisit += 1
            state.contactOpen = nil                          // the list, as the sidebar's Contacts row shows it
            state.reveal(.contacts)
            model.openContacts = false
        }
        .onChange(of: model.openApproval, initial: true) { _, approval in if approval != nil { state.reveal(.approvals) } }
        .onChange(of: model.openPage, initial: true) { _, pin in
            guard let pin else { return }
            model.openPage = nil
            state.screen?.dismissPresentations()
            state.openPage(pin)
        }
        .onChange(of: model.openWaiting, initial: true) { _, requested in
            guard requested else { return }
            state.reveal(.work)
            model.openWaiting = false
        }
        .onChange(of: model.openReminder, initial: true) { _, reminder in if reminder != nil { state.reveal(.reminders) } }
        .onChange(of: model.openMeeting, initial: true) { _, meeting in
            guard let meeting else { return }
            state.openTab(.meeting(id: meeting))
        }
        .modifier(MacCommandsOfferPresenter(store: store, isDemo: session.isDemo))
    }

    @ViewBuilder
    private var detail: some View {
        section(state.place, inTab: false)
    }

    /// What the first tab shows, or a section in a tab of its own.
    @ViewBuilder
    private func section(_ place: SidebarPlace, inTab: Bool) -> some View {
        switch place {
        case .chat:
            chat
        case .meetings:
            MeetingsWindow(client: store.client, recorder: recorder, model: model, layout: .pane,
                           openInTab: { state.openTab(.meeting(id: $0.id), title: $0.displayTitle) })
                .id(ObjectIdentifier(store.client))
        case .contacts:
            if inTab {
                ContactsTab(instances: store, isDemo: session.isDemo).environment(contactsStore).id(contactsVisit)
            } else {
                @Bindable var state = state
                ContactsScreen(instances: store, isDemo: session.isDemo, opened: $state.contactOpen)
                    .environment(contactsStore)
                    .id(contactsVisit)
            }
        case .calendar:
            CalendarScreen(client: store.client, instance: state.selection?.instance,
                           openThread: { state.open($0) }, openMeeting: { id in
                               state.openTab(.meeting(id: id))
                           }, joinAndRecord: { url in
                               try await meetingPrompts.joinAndRecord(url)
                           }, recording: recorder.starting || recorder.isRecording)
                .environment(store)
        case .artifacts:
            ArtifactsScreen(client: store.client, open: { state.openPage($0) }, archive: { state.reveal(.archive) })
                .environment(store)
        case .archive:
            DocumentArchiveScreen(client: store.client, layout: .pane, open: { state.openPage($0) })
                .id(ObjectIdentifier(store.client))
                .environment(store)
        case .approvals:
            ApprovalsScreen(client: store.client).environment(store)
        case .work:
            WorkScreen(client: store.client, openPage: { state.openPage($0) },
                       openThread: { state.open($0) })
                .environment(\.workVisit, state.workVisit)
                .environment(store)
                #if DEBUG
                .environment(\.workDevRequest, state.workDevRequest)
                #endif
        case .unread:
            UnreadScreen(client: store.client).environment(store)
        case .reminders:
            @Bindable var model = model
            RemindersScreen(client: store.client, focus: model.openReminder, snoozeFocus: $model.openReminderSnooze,
                            openThread: { state.open($0) })
                .environment(store)
        case .page:
            chat                                 // the Mac shows pages in tabs (TabArea)
        }
    }

    @ViewBuilder
    private var chat: some View {
        if !store.loaded, let error = store.error {
            InstancesLoadFailure(error: error, settings: { openSettings() })
        } else if let selection = state.selection {
            let chat = store.chat(selection)
            ChatScreen(chat: chat, openArchived: { cid in
                state.path.append(ArchivedRoute(instance: selection.instance, cid: cid))
            }, openThread: { ref in state.open(ChatSelection(selection.instance, ref)) })
            .id(ChatSelection(selection.instance, chat.ref))
            // The header's own title is the name with its state; behind a tab the title is that tab's page.
            .toolbar(removing: state.tabs.model.homeVisible ? .title : nil)
        } else if store.loaded {
            MarkMessage("No chat open", message: Text("Choose an instance to chat with."))
        } else {
            ProgressView()
        }
    }

    private var homeTitle: String {
        switch state.place {
        case .chat, .page: state.selection?.instance ?? state.place.title
        default: state.place.title
        }
    }

    private var homeSymbol: String { state.place.symbol }

    /// The tabs behind are asked about only while someone can see their dots.
    private var followsTabs: Bool { presence.phase != .background && !state.tabs.model.tabs.isEmpty }

    /// Whether the sidebar has to leave room for the documents, or the page beside the chat, in this window.
    private var tight: Bool {
        let panel = state.screen?.showDocuments ?? false
        return (panel || state.tabs.splitShown) && presence.width < ChatShell.threeColumnWidth(sidebar: sidebarWidth)
    }

    /// Sidebar, chat and documents need the window's width together: in a narrow one the sidebar gives way while the
    /// documents are open, and only then (spec §5's rule, as on an iPad). Left to the split view, three columns that do
    /// not fit relaid themselves without end. The width is the window's: the split view's own swings with its columns.
    private func fitColumns() {
        for shell in [state.shell] + state.tabs.shells.values {
            shell.width = presence.width
            shell.sidebarWidth = columns == .detailOnly ? 0 : sidebarWidth
        }
        if tight, !sidebarYielded, columns != .detailOnly {
            sidebarYielded = true
            columns = .detailOnly
        } else if !tight, sidebarYielded {
            sidebarYielded = false
            columns = .automatic
        }
    }

    /// The sidebar asked for where it does not fit beside the documents (its button, ⌃⌘S; only that shows it here, the
    /// window's width having hidden it): the documents give way to it. They come back from the toolbar, and the sidebar
    /// yields again then.
    private func sidebarAsked() {
        if columns == .detailOnly { state.tabs.sidebar = .zero }
        for shell in [state.shell] + state.tabs.shells.values {
            shell.sidebarWidth = columns == .detailOnly ? 0 : sidebarWidth
        }
        guard columns != .detailOnly, tight else { return }
        sidebarYielded = false
        state.screen?.showDocuments = false
        if state.tabs.splitShown { state.tabs.model.unsplit() }
    }

    /// A notification's chat (its thread when it names one) first, then the chat open last time, else the first
    /// instance.
    private func restore() {
        if let target = model.openChat {
            model.openChat = nil
            state.screen?.dismissPresentations()
            state.path.removeAll()
            state.open(ChatSelection(target.instance, target.ref))
            state.bringForward()
            return
        }
        // The instance shown was deleted (Settings → Instances): its chat goes. A paused one stays: it still answers.
        if let shown = state.selection?.instance, store.loaded,
           !store.instances.contains(where: { $0.name == shown }), !store.paused.contains(where: { $0.name == shown }) {
            state.path.removeAll()
            state.selection = nil
        }
        guard state.selection == nil, !store.instances.isEmpty else { return }
        let names = store.instances.map(\.name)
        let last = UserDefaults.standard.string(forKey: "chat.last") ?? ""
        state.open(ChatSelection(names.contains(last) ? last : names[0]), showing: false)
    }

    private func settle() {
        // A thread ended elsewhere while dictated into: nothing sends its draft any more.
        if let dictation = DictationUnderWay.shared.dictation, let chat = dictation.chat,
           store.resolve(chat.instance, chat.ref).isEarlier {
            dictation.stopNow()
        }
        if let settled = store.settle(state.selection) { state.selection = settled }
        state.followThreadTabs()
    }
}

/// Whether the window shows the chat: `.active` in front (the app active, the window its key or main window),
/// `.inactive` shown behind another app's window, `.background` closed, minimised, hidden or covered whole. The chat's
/// `scenePhase` is `.active` for both shown phases (it long-polls and is marked seen), `.background` otherwise.
@MainActor
@Observable
final class MacPresence {
    private(set) var phase: ScenePhase = .background
    /// The window's width.
    private(set) var width: CGFloat = .infinity
    @ObservationIgnored private weak var window: NSWindow?
    @ObservationIgnored private var observers: [NSObjectProtocol] = []
    @ObservationIgnored private weak var polledStore: InstancesStore?
    @ObservationIgnored private var pollHandoff: Task<Void, Never>?

    // The badge needs the list poll even when the window's views are gone.
    func observeInstances(_ model: AppModel) {
        let (store, shown) = withObservationTracking {
            let store = model.session?.store
            let shown = phase != .background
            if case .needsNewerServer = store?.compatibility { return (nil as InstancesStore?, shown) }
            return (store, shown)
        } onChange: { [weak self, weak model] in
            Task { @MainActor in
                if let model { self?.observeInstances(model) }
            }
        }
        store?.setWindowOnScreen(shown)
        guard polledStore !== store else { return }
        let previous = polledStore
        previous?.stop()
        polledStore = store
        pollHandoff = Task { [weak self, weak store, handoff = pollHandoff] in
            await handoff?.value
            await previous?.waitForStoppedListPoll()
            guard let store, self?.polledStore === store else { return }
            store.start()
        }
    }

    func track(_ window: NSWindow?) {
        guard let window else { return }
        // A window closed and opened again is the same window: its observers stay, its state is read again.
        defer { update(closing: false) }
        guard window !== self.window else { return }
        self.window = window
        observers.forEach(NotificationCenter.default.removeObserver)
        let center = NotificationCenter.default
        let names: [(Notification.Name, AnyObject?)] = [
            (NSApplication.didBecomeActiveNotification, nil), (NSApplication.didResignActiveNotification, nil),
            (NSApplication.didHideNotification, nil), (NSApplication.didUnhideNotification, nil),
            (NSWindow.didBecomeKeyNotification, window), (NSWindow.didResignKeyNotification, window),
            (NSWindow.didMiniaturizeNotification, window), (NSWindow.didDeminiaturizeNotification, window),
            (NSWindow.didChangeOcclusionStateNotification, window), (NSWindow.willCloseNotification, window),
            (NSWindow.didResizeNotification, window),
        ]
        observers = names.map { name, object in
            center.addObserver(forName: name, object: object, queue: .main) { [weak self] note in
                let closing = note.name == NSWindow.willCloseNotification
                MainActor.assumeIsolated { self?.update(closing: closing) }
            }
        }
    }

    /// Read the window's state again (it was opened again: no notification says so when the app is behind).
    func recheck() { update(closing: false) }

    private func update(closing: Bool) {
        if let window, width != window.frame.width { width = window.frame.width }
        if closing {
            polledStore?.flushDrafts()
            Task { await FieldDictation.stopAny() }    // nothing left on screen says that it listens
        }
        #if DEBUG
        // A dev run on a locked or sleeping screen (MacDevSession): every window there counts as covered.
        switch MacDevSession.directory != nil ? ProcessInfo.processInfo.environment["SHAFT_DEV_PRESENCE"] : nil {
        case "front": set(closing ? .background : .active); return
        case "shown": set(closing ? .background : .inactive); return
        default: break
        }
        #endif
        guard let window, !closing, window.isVisible, !window.isMiniaturized, !NSApp.isHidden,
              window.occlusionState.contains(.visible) else {
            set(.background)
            return
        }
        set(NSApp.isActive && (window.isKeyWindow || window.isMainWindow) ? .active : .inactive)
    }

    /// Only a change redraws: every app switch reads the window's state again.
    private func set(_ next: ScenePhase) {
        guard phase != next else { return }
        if next == .background { polledStore?.flushDrafts() }
        phase = next
    }
}

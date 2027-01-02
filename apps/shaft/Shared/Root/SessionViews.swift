import SHAFTKit
import SwiftUI
import UserNotifications
#if os(macOS)
import AppKit
#endif
#if canImport(UIKit)
import UIKit
#endif

/// What every platform shell shows first: why SHAFT could not start, the pairing screen, or — paired — `paired` with
/// the instances store in the environment. On iOS it polls the chat list while the app is in front.
struct SessionRoot<Paired: View>: View {
    let model: AppModel
    @ViewBuilder var paired: (SHAFTSession, InstancesStore) -> Paired
    #if !os(macOS)
    @Environment(\.scenePhase) private var scenePhase
    #endif

    var body: some View {
        Group {
            if let session = model.session {
                if let store = session.store {
                    if case .needsNewerServer(let server) = store.compatibility {
                        // §19: one clear screen instead of every call failing on an older server.
                        NeedsNewerServer(server: server, store: store)
                    } else {
                        ContactsPolling(client: store.client) { paired(session, store) }
                            .id(ObjectIdentifier(store))
                            .environment(store)
                            #if !os(macOS)
                            .onAppear { if scenePhase == .active { store.start() } }
                            .onChange(of: scenePhase) { _, phase in
                                if phase == .active { store.start() } else { store.stop() }
                            }
                            #endif
                    }
                } else {
                    PairingView(session: session)
                }
            } else {
                MarkMessage("SHAFT could not start", message: Text(model.startupError ?? "No reason was given.")) {
                    Button("Try again") { model.retryStart() }.buttonStyle(ProminentAction())
                }
            }
        }
        .environment(model)
        .onChange(of: model.session?.credential, initial: true) {
            AttachmentLoader.shared.clear()
            MailPreviewCache.shared.updatePairing(model.session?.credential)
        }
        // Once per paired store: is the server new enough for this app (§19)?
        .task(id: model.session?.store.map(ObjectIdentifier.init)) { await model.session?.store?.checkCompatibility() }
    }
}

/// Pairing (§2): paste the link `shaft web pair` prints (the Paste button reads the clipboard, which Universal
/// Clipboard fills from the Mac), and the server's own refusal is shown as it says it.
struct PairingView: View {
    let session: SHAFTSession
    @Environment(\.colorScheme) private var colorScheme
    @State private var link = ""
    @State private var pairing = false
    @State private var settings = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s16) {
                ShaftMark()
                    .padding(.top, Design.Space.s24)
                    .padding(.bottom, Design.Space.s8)
                Text("Pair with SHAFT").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
                Text("On the Mac, run this and copy the link it prints. It works once, for 10 minutes.")
                    .foregroundStyle(Color.textSecondary)
                Text("shaft web pair --name \(Self.deviceName)")
                    .font(Design.Text.code)
                    .foregroundStyle(Color.textPrimary)
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .elevatedBlock()
                    .textSelection(.enabled)
                HStack(alignment: .top, spacing: Design.Space.s8) {
                    TextField("https://…/pair?t=…", text: $link, axis: .vertical)
                        .lineLimit(1...4)
                        .textFieldStyle(.plain)
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .keyboardType(.URL)
                        #endif
                        .accessibilityLabel("Pairing link")
                        .onSubmit(pair)
                        .padding(.horizontal, Design.Space.s12)
                        .padding(.vertical, Design.Space.s12)
                        .frame(minHeight: 44)
                        .elevatedBlock()
                    // The system's Paste button: it reads the clipboard (Universal Clipboard fills it from the Mac)
                    // without the "allow paste" prompt, and is only enabled when there is text to paste.
                    PasteButton(payloadType: String.self) { strings in
                        if let text = strings.first { link = text.trimmingCharacters(in: .whitespacesAndNewlines) }
                    }
                    .labelStyle(.titleAndIcon)
                    .buttonBorderShape(.capsule)
                    // Its text is the system's white, which the dark accent fails.
                    .tint(colorScheme == .dark ? Color.operatorChip : Color.brand)
                    .frame(minHeight: 44)
                }
                Button(action: pair) {
                    HStack(spacing: Design.Space.s8) {
                        if pairing { ProgressView().controlSize(.small).tint(Color.onAccent) }
                        Text(pairing ? "Pairing…" : "Pair")
                    }
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(ProminentAction())
                .disabled(link.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || pairing)
                #if os(iOS)
                Button("Try the demo") { session.startDemo() }
                    .buttonStyle(.bordered)
                    .disabled(pairing)
                Text("Explore SHAFT with sample instances. Nothing leaves this device.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                Button("Settings") { settings = true }
                    .foregroundStyle(Color.brand)
                #endif
                if let problem = session.problem {
                    Label(problem, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(Color.danger)
                        .accessibilityAddTraits(.isStaticText)
                }
            }
            .padding(Design.Space.s24)
            .frame(maxWidth: Design.measure)
            .frame(maxWidth: .infinity)
        }
        .uxScreen("pairing")
        .background(Color.canvas.ignoresSafeArea())
        #if os(iOS)
        .sheet(isPresented: $settings) { SettingsView(session: session) }
        #endif
        .onChange(of: session.problem) { _, problem in
            if let problem { Announce.say(problem) }
        }
    }

    /// The name the pairing command suggests: what this device is.
    static var deviceName: String {
        #if os(macOS)
        "mac-app"
        #else
        UIDevice.current.userInterfaceIdiom == .pad ? "ipad-app" : "iphone-app"
        #endif
    }

    private func pair() {
        guard !pairing else { return }
        pairing = true
        Task {
            let paired = await session.pair(pasted: link)
            #if os(macOS)
            if paired { MacCommandsOfferState.notePastedPairing() }
            #endif
            pairing = false
        }
    }
}

/// A failed first load, with recovery available in the chat area on every platform.
struct InstancesLoadFailure: View {
    let error: APIError
    var settings: () -> Void
    @Environment(InstancesStore.self) private var store

    var body: some View {
        MarkMessage("Could not load chats",
                    message: Text("\(error.message)\n\(Text("Trying again every few seconds…"))")) {
            Button("Retry") {
                store.stop()
                store.start()
            }
            .buttonStyle(ProminentAction())
            Button("Settings", action: settings)
        }
    }
}

/// Shared row state slot. Idle reserves alignment without drawing a radio-like ring.
struct ConversationStateMark: View {
    let state: String
    let waiting: String?
    let failed: Bool
    fileprivate static let boxSize: CGFloat = 16

    var body: some View {
        Group {
            if waiting != nil || state == "waiting" {
                Image(systemName: "clock").foregroundStyle(Color.textSecondary)
            } else if state == "replying" {
                PulsingSymbol(name: "circle.fill", pointSize: 7, tint: .brand)
                    .font(.system(size: 7))
            } else if failed {
                Image(systemName: "exclamationmark.triangle")
                    .font(.system(size: 13)).foregroundStyle(Color.danger)
            } else {
                Color.clear
            }
        }
        .frame(width: Self.boxSize, height: Self.boxSize)
        .accessibilityHidden(true)
    }

    static func shows(state: String, waiting: String?, failed: Bool) -> Bool {
        waiting != nil || state == "waiting" || state == "replying" || failed
    }

    static func label(state: String, waiting: String?, failed: Bool) -> String {
        if waiting != nil || state == "waiting" { return "waiting" }
        if state == "replying" { return "replying" }
        return failed ? "reply failed" : "idle"
    }
}

private struct InstanceStateMark: View {
    let row: InstanceRow
    let main: FromRow?

    var body: some View {
        let state = ConversationRowState(row: row, main: main)
        Group {
            if ConversationStateMark.shows(state: state.state, waiting: state.waiting, failed: state.failed) {
                ConversationStateMark(state: state.state, waiting: state.waiting, failed: state.failed)
                    .font(.system(size: 13))
                    .scaleEffect(0.85)
            } else if row.state.hasPrefix("in a cycle") || row.state.contains("running") {
                PulsingSymbol(name: "circle.fill", pointSize: 7, tint: .warning)
                    .font(.system(size: 7))
            } else if row.state.hasPrefix("sleeping") {
                Image(systemName: "bed.double").font(.system(size: 11)).foregroundStyle(Color.textSecondary)
            } else if row.state.contains("paused") {
                Image(systemName: "pause.circle").font(.system(size: 11)).foregroundStyle(Color.textSecondary)
            } else {
                Color.clear
            }
        }
        .frame(width: SidebarMetrics.state, height: 16)
        .accessibilityHidden(true)
    }
}

enum SidebarMetrics {
    static let stateGap: CGFloat = 6
    static let nameIndent: CGFloat = state + stateGap
    #if os(macOS)
    static let state: CGFloat = 12
    static let chevron: CGFloat = 14
    static let compose: CGFloat = 20
    static let controlHeight: CGFloat = 24
    static let rowInsets = EdgeInsets(top: 2, leading: 8, bottom: 2, trailing: 8)
    /// A Mac sidebar's table keeps 4 pt between rows whatever the insets: a thread's rail reaches half of it each way,
    /// so the rails of consecutive threads join into one line.
    static let railBleed: CGFloat = 2
    #else
    static let state: CGFloat = 14
    static let chevron: CGFloat = 44
    static let compose: CGFloat = 44
    static let controlHeight: CGFloat = 44
    /// 2 pt above and below, not 6: on an iPad in landscape the destinations and the instances took most of the sidebar's
    /// height, two threads left in sight (2026-12-15). Rows keep their 44 pt target.
    static let rowInsets = EdgeInsets(top: 2, leading: 16, bottom: 2, trailing: 16)
    /// An iOS sidebar list keeps 8 pt between rows whatever the insets: a thread's rail reaches half of it each way.
    static let railBleed: CGFloat = 4
    /// The list's own margin around its cells, set on it (InstancesList) rather than left to the system, so the footer
    /// under the list (HeartbeatFooter, WhatsNewFooter) lines its marks and names up with the rows' columns. iOS 26
    /// kept 16 pt there, which the footer did not count: its rings sat 16 pt left of every other mark (2026-12-17).
    static let listMargin: CGFloat = 16
    /// Where a row's content starts: the state column's leading edge, in the sidebar's coordinates.
    static let contentLeading: CGFloat = listMargin + rowInsets.leading
    /// A row's selection fill is inset this much inside its cell (rowFill).
    static let fillInset: CGFloat = 8
    #endif
    static let threadInsets = EdgeInsets(top: 0, leading: rowInsets.leading, bottom: 0, trailing: rowInsets.trailing)
    /// A thread's time or a pinned row's instance name sits at the row's end (on iOS before the unread dot's slot).
    /// Reserving the instance buttons cost the title 34 pt on Mac and once left four letters on iPad (2026-11-15).
    static let threadTrailing: CGFloat = 8
}

struct InstanceRowView: View {
    let row: InstanceRow
    var main: FromRow? = nil
    var collapsed = false
    var notes = 0
    private var unread: Bool { main?.unread ?? row.unreadMain ?? row.unread }
    private var subline: String {
        RenderedText.plain(PartialMarkdown.closed(ConversationLabels.mainSubline(row, main: main, pendingNotes: notes)))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: SidebarMetrics.stateGap) {
                InstanceStateMark(row: row, main: main)
                Text(row.name)
                    .font(.headline)
                    .fontWeight(unread ? .bold : .semibold)
                    .lineLimit(1)
                    .layoutPriority(1)
                Spacer(minLength: 4)
                #if os(iOS)
                // The badge before the time and the dot in a slot of its own after it: every instance's time in one
                // column, wherever a dot or a badge shows (2026-12-17).
                if collapsed, let count = row.unreadThreads, count > 0 {
                    Text("\(count)").font(.caption).padding(.horizontal, 6)
                        .background(Color.rowSelected, in: Capsule())
                }
                if let last = main?.last ?? row.last {
                    // Never squeezed: the title's layout priority would wrap it one character per line.
                    Text(SidebarStamp.text(last)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        .fixedSize()
                }
                UnreadDotSlot(unread: unread)
                #else
                if unread { Circle().fill(Color.brand).frame(width: 6, height: 6) }
                if collapsed, let count = row.unreadThreads, count > 0 {
                    Text("\(count)").font(.caption).padding(.horizontal, 6)
                        .background(Color.rowSelected, in: Capsule())
                }
                #endif
                #if os(macOS)
                if let last = main?.last ?? row.last {
                    Text(SidebarStamp.text(last)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        .fixedSize()
                }
                #endif
            }
            if !subline.isEmpty {
                Text(subline)
                    .font(.subheadline).foregroundStyle(Color.textSecondary)
                    .lineLimit(1)
                    .padding(.leading, SidebarMetrics.nameIndent)
            }
        }
        .foregroundStyle(Color.textPrimary)
        #if os(macOS)
        .frame(minHeight: subline.isEmpty ? 24 : 36)
        #else
        .frame(minHeight: 44)
        #endif
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(SidebarRowLabels.instance(row, main: main, collapsed: collapsed, subline: subline))
    }
}

/// The sidebar's canonical identity: Main is `.from`, or `.current` on a confirmed legacy server.
struct ChatSelection: Hashable {
    var instance: String
    var ref: ChatRef?

    init(_ instance: String, _ ref: ChatRef? = nil) {
        self.instance = instance
        self.ref = ref ?? .from
    }

    /// Keep exactly the ref used by the row tag.
    static func settled(_ instance: String, _ ref: ChatRef) -> ChatSelection {
        ChatSelection(instance, ref)
    }
}

extension InstancesStore {
    /// The conversation `selection` shows now.
    func resolve(_ selection: ChatSelection) -> ChatRef {
        resolve(selection.instance, selection.ref)
    }

    /// Resolve capability or lifecycle changes without changing Main's identity.
    func settle(_ selection: ChatSelection?) -> ChatSelection? {
        guard let selection else { return nil }
        let resolved = resolve(selection)
        if selection.ref == nil, resolved == .current { return nil }
        let settled = ChatSelection.settled(selection.instance, resolved)
        return settled == selection ? nil : settled
    }

    /// End `ended`'s conversation (§7.3), confirmed in the sidebar. Returns where a screen still showing it goes: the
    /// instance's Main for a thread, as an empty thread's close does; nil when it stays (Main, or the end refused). It
    /// stayed on the ended thread as an earlier chat, stuck on "Loading the chat…" (2026-12-04).
    func end(_ ended: ChatSelection) async -> ChatSelection? {
        if let ref = ended.ref { await FieldDictation.stop(in: chat(ended.instance, ref)) }
        guard let ref = ended.ref, await chat(ended.instance, ref).end(), case .thread = ref else { return nil }
        return ChatSelection(ended.instance, defaultRef(ended.instance))
    }

    /// The store of the conversation `selection` shows.
    func chat(_ selection: ChatSelection) -> ChatStore {
        chat(selection.instance, resolve(selection))
    }
}

/// Device-local disclosure state, shared with the Mac's visible-row keyboard navigation.
enum SidebarDisclosure {
    static let key = "chat.expandedInstances"
    static func values(_ raw: String) -> [String: Bool] {
        guard let data = raw.data(using: .utf8) else { return [:] }
        return (try? JSONDecoder().decode([String: Bool].self, from: data)) ?? [:]
    }
    static func expanded(_ name: String) -> Bool {
        values(UserDefaults.standard.string(forKey: key) ?? "")[name] ?? false
    }
    static func set(_ name: String, expanded: Bool) {
        var values = values(UserDefaults.standard.string(forKey: key) ?? "")
        values[name] = expanded
        if let data = try? JSONEncoder().encode(values), let raw = String(data: data, encoding: .utf8) {
            UserDefaults.standard.set(raw, forKey: key)
        }
    }
}

/// Which thread groups (ThreadGroups) the operator folded, per instance, on this device: Older starts folded, the others
/// open.
enum ThreadGroupFolding {
    static let key = "chat.foldedThreadGroups"
    static func values(_ raw: String) -> [String: Bool] { SidebarDisclosure.values(raw) }
    static func folded(_ name: String, _ group: ThreadGroup, raw: String? = nil) -> Bool {
        guard group != .latest else { return false }
        return values(raw ?? UserDefaults.standard.string(forKey: key) ?? "")["\(name)/\(group.id)"] ?? group.foldedByDefault
    }
    static func set(_ name: String, _ group: ThreadGroup, folded: Bool) {
        var values = values(UserDefaults.standard.string(forKey: key) ?? "")
        values["\(name)/\(group.id)"] = folded
        if let data = try? JSONEncoder().encode(values), let raw = String(data: data, encoding: .utf8) {
            UserDefaults.standard.set(raw, forKey: key)
        }
    }

    /// The threads in the order the sidebar shows them: by group, a folded group's left out (its headers are shown
    /// only when there is more than one group), a thread listed in two places once, at the first. What the Mac's
    /// Next/Previous Chat walks: a thread met twice would send it back to the first each time.
    static func visible(_ name: String, _ groups: ThreadGroups, raw: String? = nil) -> [ThreadRow] {
        var met: Set<String> = []
        return groups.sections.flatMap { section in
            groups.showsHeaders && folded(name, section.group, raw: raw) ? [] : section.threads
        }
        .filter { met.insert($0.id).inserted }
    }
}

/// The instance whose Archive sheet is open from the sidebar.
private struct ArchiveSheet: Identifiable {
    let instance: String
    var id: String { instance }
}

struct InstancesList: View {
    var switcher = false
    @Binding var selection: ChatSelection?
    var settings: () -> Void
    var meetings: (() -> Void)? = nil
    var approvals: (() -> Void)? = nil
    /// Open Work: what every instance is working on or waiting on the operator for.
    var work: (() -> Void)? = nil
    /// Open Unread: every reply not read yet, across instances and threads.
    var unread: (() -> Void)? = nil
    var contacts: (() -> Void)? = nil
    var calendar: (() -> Void)? = nil
    var artifacts: (() -> Void)? = nil
    /// Open the document archive; the row shows only when the server has one.
    var archive: (() -> Void)? = nil
    /// Open Reminders; the row shows only when an instance may set reminders or one is active.
    var reminders: (() -> Void)? = nil
    /// What the detail pane shows: a chat, Meetings or Reminders. Meetings and Reminders are destinations as a chat
    /// is (HIG, Sidebars): their row is drawn selected while they are on screen, and no chat row is.
    var place: SidebarPlace = .chat
    /// A meeting recording on this device since then: said on the Meetings row, wherever the app is.
    var recordingSince: Date? = nil
    /// The Mac's Meetings in a window of its own, from the Meetings row's menu.
    var meetingsWindow: (() -> Void)? = nil
    /// Show a pinned artifact or document over the detail pane (§10.9, PinnedPage); nil: no Pinned section.
    var openArtifact: ((SidebarPin) -> Void)? = nil
    /// Open a closed thread read-only (the Archive row's sheet, archived search results); nil: no Archive row.
    var openArchived: ((ArchivedRoute) -> Void)? = nil
    var sidebarVisible = true
    /// The Mac's Open in New Tab on a thread.
    var openInTab: ((ChatSelection) -> Void)? = nil
    /// The same on a section's row (Unread, Calendar…).
    var openPlaceInTab: ((SidebarPlace) -> Void)? = nil
    @Environment(InstancesStore.self) private var store
    @Environment(ContactsStore.self) private var contactsStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    #if os(macOS)
    @Environment(\.appUpdates) private var appUpdates
    #endif
    @AppStorage(SidebarDisclosure.key) private var expanded = ""
    @AppStorage(ThreadGroupFolding.key) private var foldedRaw = ""
    @AppStorage(SidebarSections.storageKey) private var hiddenRaw = ""
    @AppStorage(ThreadListStyle.storageKey) private var styleRaw = ThreadListStyle.groups.rawValue
    @AppStorage(SidebarCowork.storageKey) private var coworkToday = false
    @State private var sidebarNow = Date()
    /// The sidebar's search: thread titles and last lines of every instance, and its archived threads.
    @State private var query = ""
    @State private var archived: [String: [ChatSummary]] = [:]
    @State private var archiveReads: [String: ReadState] = [:]
    @State private var archiveGeneration = 0
    @State private var archiveSheet: ArchiveSheet?
    @State private var closing: ChatSelection?
    @State private var renaming: ChatSelection?
    @State private var newTitle = ""
    @State private var hovering: String?
    @State private var documentRenameInstances: Set<String> = []
    @State private var artifactRenameInstances: Set<String> = []
    @State private var groupActions = ThreadGroupActions()
    #if os(macOS)
    /// The custom group whose header a dragged thread is over.
    @State private var dropGroup: String?
    #endif
    @State private var pageRenameTarget: PageRenameTarget?
    @State private var pageRenameError: String?
    @State private var documentRenameFailed = false
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    #if os(macOS)
    @Environment(\.serverUpdater) private var serverUpdater
    @Environment(\.serverRestartFallback) private var serverRestartFallback
    #endif
    /// What's new (the server's release notes) is open in its sheet.
    @State private var whatsNew = false
    @FocusState private var composeFocus: String?
    /// The sidebar's own search field holds the keyboard: only then does the list make room for it.
    @FocusState private var searchFocused: Bool

    var body: some View {
        List(selection: $selection.uxRows("sidebar") { $1 != nil && $1 != $0 }) {
            if searching {
                searchResults
            } else {
                browseRows
            }
        }
        .uxScreen("sidebar", visible: sidebarVisible)
        .modifier(SidebarDayUpdates(now: $sidebarNow))
        .tint(Color.brand)
        #if os(iOS)
        .uxSearchable(text: $query, prompt: Text("Search threads"))
        .searchFocused($searchFocused)
        #else
        .uxSearchable(text: $query, placement: .sidebar, prompt: Text("Search threads"))
        #endif
        .task(id: searching ? searchInstances : nil) {
            if searching { await loadArchived(reset: true) }
        }
        .task(id: pinnedArtifactInstances) { await loadArtifactRenameCapabilities() }
        .task(id: pinnedDocumentInstances) { await loadDocumentRenameCapabilities() }
        .promptPageRename($pageRenameTarget, rename: renamePinnedPage)
        .threadGroupPrompts(groupActions)
        .alert(documentRenameFailed ? "Could not rename document" : "Could not rename artifact", isPresented: Binding(
            get: { pageRenameError != nil }, set: { if !$0 { pageRenameError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(pageRenameError ?? "")
        }
        .sheet(item: $archiveSheet) { sheet in
            EarlierChatsSheet(instance: sheet.instance, open: { cid in
                openArchived?(ArchivedRoute(instance: sheet.instance, cid: cid))
            }, reopen: { ref in
                selection = ChatSelection(sheet.instance, ref)
            })
        }
        #if os(iOS)
        .scrollContentBackground(.hidden)
        .contentMargins(.horizontal, SidebarMetrics.listMargin, for: .scrollContent)
        .listSectionSpacing(0)
        .environment(\.defaultMinListRowHeight, 44)
        .background(Color.elevated)
        // The rows scrolled up read clearly behind the search field and the title (iPad, 2026-12-15): a hard edge
        // hides them there.
        .scrollEdgeEffectStyle(.hard, for: .top)
        #else
        .listStyle(.sidebar)
        .environment(\.defaultMinListRowHeight, 28)
        .background(QuietListSelection())
        #endif
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 0) {
                HeartbeatFooter(sidebarVisible: sidebarVisible)
                #if os(macOS)
                if let appUpdates { AppUpdateFooter(updates: appUpdates) }
                #endif
                WhatsNewFooter { whatsNew = true }
            }
        }
        #if os(iOS)
        // The keyboard of the chat's composer (or a hardware keyboard's bar) lifted the footer over the rows, which
        // showed under it (iPad, 2026-12-17). Only the sidebar's own search field, focused, makes room for it: by focus,
        // not by the query, so the list does not jump at the first letter typed.
        .ignoresSafeArea(.keyboard, edges: searchFocused ? [] : .bottom)
        #endif
        .sheet(isPresented: $whatsNew) {
            WhatsNewSheet(store: store)
                #if os(macOS)
                .environment(\.serverUpdater, serverUpdater)
                .environment(\.serverRestartFallback, serverRestartFallback)
                #endif
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh()
            await loadArtifactRenameCapabilities()
            await loadDocumentRenameCapabilities()
            await store.refreshMovedThreads(all: true)
            await contactsStore.refresh()
        }
        .onChange(of: selection) { _, chosen in
            if chosen != nil { TransitionClock.beginIfIdle("open chat") }
            if let chosen { SidebarDisclosure.set(chosen.instance, expanded: true) }
        }
        // The section of the thread on screen opens: when it is chosen, here or elsewhere, and when it goes to another
        // one (a move on another device, a list that came after the choice). Folded again by hand, it stays so.
        .onChange(of: selectedPlace) { _, place in
            if let place, ThreadGroupFolding.folded(place.instance, place.group, raw: foldedRaw) {
                ThreadGroupFolding.set(place.instance, place.group, folded: false)
            }
        }
        .navigationTitle(title)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button(action: settings) { Image(systemName: "gearshape") }.accessibilityLabel("Settings")
            }
        }
        .confirmationDialog(closeTitle, isPresented: Binding(get: { closing != nil }, set: { if !$0 { closing = nil } }),
                            titleVisibility: .visible) {
            Button("Archive") {
                if let closing { end(closing) }
                closing = nil
            }
            Button("Cancel", role: .cancel) { closing = nil }
        } message: {
            Text("It leaves the sidebar and stays in Archived threads, where you can read it or reopen it. Nothing is deleted. \(closing?.instance ?? "") writes up what matters in its journal.")
        }
        .alert("Rename the thread", isPresented: Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })) {
            TextField("Title", text: $newTitle)
            Button("Rename") {
                if let renaming, let ref = renaming.ref {
                    Task { await store.chat(renaming.instance, ref).rename(newTitle) }
                }
            }
            .disabled(newTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Cancel", role: .cancel) {}
        }
    }

    private struct SelectedPlace: Equatable {
        let instance: String
        let thread: String
        let group: ThreadGroup

        /// By the group's id: one renamed, or whose context changed, is the same place.
        static func == (a: Self, b: Self) -> Bool {
            (a.instance, a.thread, a.group.id) == (b.instance, b.thread, b.group.id)
        }
    }

    private var selectedPlace: SelectedPlace? {
        guard let selection, case .thread(let id) = selection.ref, let threads = store.threads(selection.instance),
              let group = shownGroups(threads).home(of: id) else { return nil }
        return SelectedPlace(instance: selection.instance, thread: id, group: group)
    }

    private var searching: Bool { !ThreadSearch.words(query).isEmpty }

    private var todayCowork: CoworkToday { SidebarCowork.today(enabled: coworkToday, now: sidebarNow) }

    private func shownGroups(_ threads: ThreadsResponse) -> ThreadGroups {
        ThreadGroups.shown(threads, raw: hiddenRaw, styleRaw: styleRaw, cowork: todayCowork)
    }

    /// The sidebar as it is browsed: destinations, pinned artifacts, then each instance with its threads in groups.
    @ViewBuilder private var browseRows: some View {
            if let unread {
                UnreadRow(count: store.instances.unreadConversations,
                          loading: !store.loaded && store.listRead.isPending(hasRows: false) && store.error == nil,
                          open: unread)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .unread))
                    .accessibilityAddTraits(place == .unread ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .unread, openInTab: openPlaceInTab))
            }
            ForEach(SidebarCowork.rows(in: store, today: todayCowork), id: \.selection) { tag, thread in
                threadRow(tag.instance, thread, in: nil, home: true, last: true)
                    .moveDisabled(true)
            }
            if let name = SidebarCowork.starter(in: store, today: todayCowork) {
                Button {
                    Task { await store.openCowork(name) { selection = ChatSelection(name, $0) } }
                } label: {
                    CoworkRow(thread: nil, instance: store.instances.count > 1 ? name : nil)
                }
                .buttonStyle(.plain)
                .disabled(store.creatingThread.contains(name))
                .listRowInsets(SidebarMetrics.rowInsets)
                .listRowSeparator(.hidden)
                .listRowBackground(rowFill(selected: false))
                .moveDisabled(true)
            }
            if let work {
                WorkSidebarRow(counts: store.waiting,
                               loading: !store.loaded && store.waiting == nil && store.error == nil, open: work)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .work))
                    .accessibilityAddTraits(place == .work ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .work, openInTab: openPlaceInTab))
            }
            if let approvals, place == .approvals || (store.approvals?.pending ?? 0) > 0 {
                ApprovalsRow(pending: store.approvals?.pending ?? 0, open: approvals)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .approvals))
                    .accessibilityAddTraits(place == .approvals ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .approvals, openInTab: openPlaceInTab))
            }
            if let contacts, contactsStore.hasConversations {
                ContactsRow(waiting: contactsStore.waiting, open: contacts)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .contacts))
                    .accessibilityAddTraits(place == .contacts ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .contacts, openInTab: openPlaceInTab))
            }
            if let calendar {
                CalendarRow(open: calendar)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .calendar))
                    .accessibilityAddTraits(place == .calendar ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .calendar, openInTab: openPlaceInTab))
            }
            if let artifacts {
                ArtifactsRow(open: artifacts)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .artifacts))
                    .accessibilityAddTraits(place == .artifacts ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .artifacts, openInTab: openPlaceInTab))
            }
            if let archive, store.hasArchive {
                ArchiveRow(open: archive)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .archive))
                    .accessibilityAddTraits(place == .archive ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .archive, openInTab: openPlaceInTab))
            }
            if let reminders, let counts = store.reminders, counts.shown {
                RemindersRow(counts: counts, open: reminders)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .reminders))
                    .accessibilityAddTraits(place == .reminders ? .isSelected : [])
                    .modifier(PlaceRowMenu(place: .reminders, openInTab: openPlaceInTab))
            }
            if let meetings {
                MeetingsRow(recordingSince: recordingSince, counts: store.meetings, open: meetings)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(rowFill(selected: place == .meetings))
                    .accessibilityAddTraits(place == .meetings ? .isSelected : [])
                    .contextMenu {
                        Button("Open") { meetings() }
                        if let openPlaceInTab { Button("Open in New Tab") { openPlaceInTab(.meetings) } }
                        if let meetingsWindow { Button("Open in New Window", action: meetingsWindow) }
                    }
            }
            if openArtifact != nil, !store.pins.isEmpty {
                Section {
                    ForEach(store.pins) { pin in pinRow(pin) }
                } header: {
                    Text("Pinned").font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary)
                }
            }
            #if os(macOS)
            Section {
                instanceRows
            } header: {
                Text("Chats").font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary)
            }
            #else
            instanceRows
            #endif
    }

    @ViewBuilder private var instanceRows: some View {
        let hasRows = !store.instances.isEmpty
        // Known rows stand as they are while a newer list comes: a line above them would move them at every launch.
        if store.loaded { LoadWarnings(store.listRead.failure) { await store.refresh() } }
        if store.loaded, let error = store.error, error.message != store.listRead.failure {
            Label(error.message, systemImage: "exclamationmark.triangle")
                .font(.footnote).foregroundStyle(Color.warning)
        }
        if store.listRead.isPending(hasRows: hasRows) {
            LoadPending("Loading instances…")
        } else if store.listRead.isEmpty(hasRows: hasRows) && store.error == nil {
            Text("No instances yet. They are created from the terminal with `shaft new <name>`.")
                .foregroundStyle(Color.textSecondary)
        }
        ForEach(store.instances) { row in
            #if os(iOS)
            Section { instanceContents(row) }
            #else
            instanceContents(row)
            #endif
        }
    }

    @ViewBuilder private func instanceContents(_ row: InstanceRow) -> some View {
        instanceRow(row)
        if isExpanded(row.name), store.threadsState(row.name) != .unsupported {
            let threads = store.threads(row.name)
            let read = store.threadsRead[row.name] ?? ReadState()
            if read.failure != store.listRead.failure {              // a server that is away is said once, above
                LoadWarnings(read.failure) { await store.refreshThreads(row.name) }
                    .listRowInsets(SidebarMetrics.threadInsets)
            }
            if let threads {
                threadRows(row.name, threads)
            } else if read.isPending(hasRows: false) {
                HStack {
                    ProgressView().controlSize(.small).accessibilityHidden(true)
                    Text("Loading threads…").font(.footnote).foregroundStyle(Color.textSecondary)
                }
                .listRowInsets(SidebarMetrics.threadInsets)
            }
        }
    }

    private var closeTitle: String { String(localized: "Archive this thread?") }

    private func isExpanded(_ name: String) -> Bool { SidebarDisclosure.values(expanded)[name] ?? false }

    private func composeVisible(_ name: String) -> Bool {
        selection?.instance == name || hovering == name || composeFocus == name
    }

    private func instanceRow(_ row: InstanceRow) -> some View {
        let tag = ChatSelection(row.name, store.defaultRef(row.name))
        let list = store.threads(row.name)
        let hasThreads = list?.threads.contains { !$0.isEmptyCowork } == true || list?.groups?.isEmpty == false
        return HStack(spacing: 4) {
            InstanceRowView(row: row, main: store.threads(row.name)?.from, collapsed: !isExpanded(row.name),
                            notes: store.pendingNotes[row.name]?.count ?? 0)
                .contentShape(Rectangle())
                .onTapGesture {
                    UXLog.shared.record(.control, "row", at: UXPlace(file: #fileID, line: #line, function: #function),
                                        ["list": .word("sidebar")])
                    SidebarDisclosure.set(row.name, expanded: true)
                    selection = tag
                }
            #if os(macOS)
            composeButton(row.name)
                .frame(width: SidebarMetrics.compose, height: 24)
                .opacity(composeVisible(row.name) ? 1 : 0)
                .allowsHitTesting(composeVisible(row.name))
                .accessibilityHidden(!composeVisible(row.name))
            #else
            Group {
                if composeVisible(row.name) { composeButton(row.name) }
                else { Color.clear.accessibilityHidden(true) }
            }
            .frame(width: SidebarMetrics.compose, height: SidebarMetrics.controlHeight)
            #endif
            if hasThreads {
                Button { SidebarDisclosure.set(row.name, expanded: !isExpanded(row.name)) } label: {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Color.textSecondary)
                        .rotationEffect(.degrees(isExpanded(row.name) ? 90 : 0))
                        .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: isExpanded(row.name))
                        .frame(width: SidebarMetrics.chevron, height: SidebarMetrics.controlHeight)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(SidebarRowLabels.disclosure(row.name, expanded: isExpanded(row.name)))
            } else {
                Color.clear.frame(width: SidebarMetrics.chevron, height: SidebarMetrics.controlHeight)
                    .accessibilityHidden(true)
            }
        }
        .tag(tag)
        .onHover { hovering = $0 ? row.name : nil }
        .listRowInsets(SidebarMetrics.rowInsets)
        .listRowSeparator(.hidden)
        .listRowBackground(rowFill(selected: place == .chat && selection == tag))
        .contextMenu {
            Button("New thread") { newThread(row.name) }.disabled(store.threads(row.name) == nil)
            Toggle("Sort by Latest Message", isOn: Binding(
                get: { ThreadListStyle.stored(styleRaw) == .latest },
                set: { styleRaw = ($0 ? ThreadListStyle.latest : .groups).rawValue }
            ))
            newGroupButton(row.name)
            moveInstanceMenu(row.name)
        }
        .accessibilityAction(named: "Sort by Latest Message") {
            styleRaw = (ThreadListStyle.stored(styleRaw) == .latest ? ThreadListStyle.groups : .latest).rawValue
        }
        .accessibilityAction(named: "New thread") { newThread(row.name) }
        .accessibilityActions {
            newGroupButton(row.name)
            moveInstanceMenu(row.name)
        }
        #if os(iOS)
        .swipeActions(edge: .leading, allowsFullSwipe: false) {
            Button { newThread(row.name) } label: { Label("New thread", systemImage: "square.and.pencil") }
                .tint(Color.brand).disabled(store.threads(row.name) == nil)
        }
        #endif
    }

    @ViewBuilder private func newGroupButton(_ name: String) -> some View {
        if ThreadListStyle.stored(styleRaw) == .groups, store.supportsGroups(name) {
            Button("New Group…") { groupActions.askNew(name) }
        }
    }

    /// New thread on a click, as ever; held down (or right-clicked), also New Group….
    private func composeButton(_ name: String) -> some View {
        Menu {
            Button("New thread") { newThread(name) }
            newGroupButton(name)
        } label: {
            NewThreadIcon(starting: store.creatingThread.contains(name))
                #if os(iOS)
                .frame(width: SidebarMetrics.compose, height: SidebarMetrics.controlHeight)
                .contentShape(Rectangle())
                #endif
        } primaryAction: {
            newThread(name)
        }
        .menuIndicator(.hidden)
        .buttonStyle(.borderless)
        .focused($composeFocus, equals: name)
        .disabled(store.threads(name) == nil || store.creatingThread.contains(name))
        .accessibilityLabel("New thread with \(name)")
    }

    /// A pinned artifact or document: its title and instance; a tap shows it over the detail pane, drawn selected while
    /// it shows there, Unpin in its menu.
    private func pinRow(_ pin: SidebarPin) -> some View {
        Button { openArtifact?(pin) } label: {
            PinnedRowView(pin: pin, changed: store.listConfirmed && store.pageMarks.isNew(pin))
        }
        .buttonStyle(.plain)
        .help(pin.path.map { "\(pin.title) (\(pin.instance)/\($0))" } ?? "\(pin.title) (\(pin.instance))")
        .listRowInsets(SidebarMetrics.rowInsets)
        .listRowSeparator(.hidden)
        .listRowBackground(rowFill(selected: !switcher && place.shows(pin)))
        .accessibilityAddTraits(!switcher && place.shows(pin) ? .isSelected : [])
        .contextMenu {
            Text(pin.title)
            Button("Open") { openArtifact?(pin) }
            if pin.kind == .artifact, artifactRenameInstances.contains(pin.instance), screen?.archived != true {
                PageRenameButton {
                    pageRenameTarget = PageRenameTarget(instance: pin.instance, slug: pin.slug, title: pin.title)
                }
            }
            if let path = pin.path, documentRenameInstances.contains(pin.instance), screen?.archived != true {
                PageRenameButton {
                    pageRenameTarget = PageRenameTarget(instance: pin.instance, path: path, title: pin.title)
                }
            }
            Button("Unpin from Sidebar") { unpin(pin) }
        }
        .accessibilityAction(named: "Unpin from Sidebar") { unpin(pin) }
        #if os(iOS)
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            Button("Unpin") { unpin(pin) }.tint(Color.brand)
        }
        #endif
    }

    private var pinnedArtifactInstances: Set<String> {
        Set(store.pins.filter { $0.kind == .artifact }.map(\.instance))
    }

    private func loadArtifactRenameCapabilities() async {
        let names = pinnedArtifactInstances
        artifactRenameInstances.formIntersection(names)
        let client = store.client
        await withTaskGroup(of: (String, Bool?).self) { group in
            for instance in names {
                group.addTask { (instance, try? await client.artifacts(instance).canRename) }
            }
            for await (instance, canRename) in group {
                guard !Task.isCancelled, pinnedArtifactInstances.contains(instance), let canRename else { continue }
                if canRename { artifactRenameInstances.insert(instance) }
                else { artifactRenameInstances.remove(instance) }
            }
        }
    }

    private var pinnedDocumentInstances: Set<String> {
        Set(store.pins.filter { $0.kind == .document }.map(\.instance))
    }

    private func loadDocumentRenameCapabilities() async {
        let names = pinnedDocumentInstances
        documentRenameInstances.formIntersection(names)
        for instance in names {
            guard let list = try? await store.client.docs(instance) else { continue }
            guard !Task.isCancelled, pinnedDocumentInstances.contains(instance) else { continue }
            if list.canRename { documentRenameInstances.insert(instance) }
            else { documentRenameInstances.remove(instance) }
        }
    }

    private func renamePinnedPage(_ target: PageRenameTarget, _ title: String) {
        guard screen?.archived != true else { return }
        if let path = target.path {
            guard documentRenameInstances.contains(target.instance) else { return }
            let docs = DocumentsStore(client: store.client, instance: target.instance)
            Task {
                if !(await docs.rename(path, title: title, updating: store)) {
                    documentRenameFailed = true
                    pageRenameError = docs.error?.message
                }
            }
            return
        }
        guard artifactRenameInstances.contains(target.instance) else { return }
        let artifacts = ArtifactsStore(client: store.client, instance: target.instance)
        Task {
            if !(await artifacts.rename(target.slug, title: title, updating: store)) {
                documentRenameFailed = false
                pageRenameError = artifacts.error?.message
            }
        }
    }

    private func unpin(_ pin: SidebarPin) {
        Task { await store.setPin(pin, pinned: false) }
    }

    /// The instance's threads in their groups (ThreadGroups): pinned, the operator's own groups, topics, meetings,
    /// reminders, then the topics quiet for two weeks under a folded Older; each group under a header that folds it,
    /// when there is more than one; then the Archive row. Each group keeps the server's order (pins, upcoming events by
    /// start, the rest by last update or as the operator dragged them); only the movable rows of one group are dragged,
    /// within it, or on the Mac onto the header of a group of his. A thread in two places (a meeting in a group, say)
    /// has its selectable row in its home (`ThreadGroups.home`): a List takes one row per selection.
    @ViewBuilder private func threadRows(_ name: String, _ threads: ThreadsResponse) -> some View {
        let groups = shownGroups(threads)
        ForEach(groups.sections) { section in
            if let group = section.group.custom {
                customHeader(name, group, section)
            } else if groups.showsHeaders {
                groupHeader(name, section)
            }
            // A folded group still shows the thread on screen (chosen by a notification before the list came, or a
            // topic that went quiet into Older while open); that lone row is not dragged.
            let folded = groups.showsHeaders && ThreadGroupFolding.folded(name, section.group, raw: foldedRaw)
            let canMove = !folded && section.group != .latest
            ForEach(folded ? section.threads.filter {
                selection == ChatSelection(name, .thread($0.id)) && groups.home(of: $0.id) == section.group
            } : section.threads) { thread in
                threadRow(name, thread, in: section.group, home: groups.home(of: thread.id) == section.group,
                          last: openArchived == nil && thread.id == section.threads.last?.id
                          && section.id == groups.sections.last?.id)
                    .moveDisabled(!canMove || thread.movable != true || store.moving.contains(name))
            }
            .onMove(perform: !canMove ? nil : { source, destination in
                guard source.count == 1, let index = source.first,
                      let move = groups.drop(in: section.group, from: index, to: destination) else { return }
                UXLog.shared.record(.control, "drop", at: UXPlace(file: #fileID, line: #line, function: #function),
                                    ["kind": .word("thread.reorder")])
                Task { await store.moveThread(name, id: move.id, after: move.after) }
                selectionHaptic()
            })
        }
        if openArchived != nil {
            archiveRow(name)
        }
    }

    /// A group's header: its name and count, folding it on a tap; a dot while it is folded over an unread thread.
    private func groupHeader(_ name: String, _ section: ThreadGroups.Section) -> some View {
        let folded = ThreadGroupFolding.folded(name, section.group, raw: foldedRaw)
        return Button {
            ThreadGroupFolding.set(name, section.group, folded: !folded)
            selectionHaptic()
        } label: {
            ThreadGroupHeaderView(group: section.group, count: section.threads.count, folded: folded,
                                  unread: folded && section.unread)
        }
        .buttonStyle(.plain)
        .listRowInsets(SidebarMetrics.threadInsets)
        .listRowSeparator(.hidden)
        .listRowBackground(Color.clear)
        .moveDisabled(true)
        .accessibilityLabel(SidebarRowLabels.group(section.group, count: section.threads.count, folded: folded))
    }

    /// The header of a group of the operator's: its name as he wrote it, how many of its threads have unread messages,
    /// + for a thread that starts in it, its commands. A thread dropped on it moves into it (Mac).
    private func customHeader(_ name: String, _ group: CustomThreadGroup, _ section: ThreadGroups.Section) -> some View {
        let folded = ThreadGroupFolding.folded(name, section.group, raw: foldedRaw)
        return HStack(spacing: 4) {
            Button {
                ThreadGroupFolding.set(name, section.group, folded: !folded)
                selectionHaptic()
            } label: {
                CustomGroupHeaderView(name: group.name, unread: section.unreadCount, folded: folded)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(SidebarRowLabels.custom(group.name, count: section.threads.count,
                                                        unread: section.unreadCount, folded: folded))
            #if os(macOS)
            Menu { CustomGroupMenu(instance: name, group: group, actions: groupActions) } label: {
                Image(systemName: "ellipsis").font(.system(size: 11)).foregroundStyle(Color.textSecondary)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .tint(Color.textSecondary)      // the sidebar's accent otherwise
            .frame(width: SidebarMetrics.compose, height: SidebarMetrics.controlHeight)
            .accessibilityLabel("Actions for the group \(group.name)")
            #endif
            Button { newThread(name, in: group) } label: {
                Image(systemName: "plus").font(.system(size: 12, weight: .medium)).foregroundStyle(Color.textSecondary)
                    .frame(width: SidebarMetrics.compose, height: SidebarMetrics.controlHeight)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .disabled(store.creatingThread.contains(name))
            .help("New thread in \(group.name)")
            .accessibilityLabel("New thread in \(group.name)")
        }
        .listRowInsets(SidebarMetrics.threadInsets)
        .listRowSeparator(.hidden)
        .listRowBackground(customHeaderFill(group))
        .moveDisabled(true)
        .contextMenu {
            Button("New thread") { newThread(name, in: group) }.disabled(store.creatingThread.contains(name))
            CustomGroupMenu(instance: name, group: group, actions: groupActions)
        }
        .accessibilityActions { CustomGroupMenu(instance: name, group: group, actions: groupActions) }
        #if os(macOS)
        .onDrop(of: [ThreadDrag.type], isTargeted: Binding(get: { dropGroup == group.id }, set: {
            if $0 { dropGroup = group.id } else if dropGroup == group.id { dropGroup = nil }
        })) { providers in
            ThreadDrag.thread(of: name, in: providers) { id in
                guard store.threads(name)?.threads.first(where: { $0.id == id })?.groupID != group.id else { return }
                UXLog.shared.record(.control, "drop", at: UXPlace(file: #fileID, line: #line, function: #function),
                                    ["kind": .word("thread.group")])
                groupActions.assign(name, thread: id, to: group.id, in: store)
            }
        }
        #endif
    }

    private func customHeaderFill(_ group: CustomThreadGroup) -> some View {
        #if os(macOS)
        rowFill(selected: dropGroup == group.id)
        #else
        Color.clear
        #endif
    }

    /// The instance's closed threads, searchable, in a sheet.
    private func archiveRow(_ name: String) -> some View {
        Button { archiveSheet = ArchiveSheet(instance: name) } label: {
            ThreadArchiveRowView()
        }
        .buttonStyle(.plain)
        .listRowInsets(SidebarMetrics.threadInsets)
        .listRowSeparator(.hidden)
        .listRowBackground(Color.clear)
        .moveDisabled(true)
        .accessibilityLabel("Archived threads of \(name)")
    }

    /// Search results: the open threads whose title or last line holds every word, by instance, then the archived ones.
    @ViewBuilder private var searchResults: some View {
        let open = store.instances.compactMap { row -> (String, [ThreadRow])? in
            guard let list = store.threads(row.name) else { return nil }
            let threads = ThreadListStyle.stored(styleRaw) == .latest
                ? ThreadGroups.shown(list, raw: hiddenRaw, styleRaw: styleRaw).sections.flatMap(\.threads)
                : list.threads.filter { !$0.isEmptyCowork }
            let hits = threads.filter { ThreadSearch.matches(query, $0.title, $0.line) }
            return hits.isEmpty ? nil : (row.name, hits)
        }
        let closed = store.instances.flatMap { row in
            (archived[row.name] ?? []).filter { ThreadSearch.matches(query, $0.shownTitle, $0.excerpt) }.map { (row.name, $0) }
        }
        let reads = searchInstances.map { name in
            let archive = archiveReads[name] ?? ReadState()
            return store.threadsState(name) == .unsupported
                ? archive : ReadState.all([store.threadsRead[name] ?? ReadState(), archive])
        }
        let state = ReadState.all([store.listRead] + reads)
        let hasHits = !open.isEmpty || !closed.isEmpty
        let failures = searchFailures(reads)
        LoadWarnings(failures: failures, showInstance: true) { await retrySearch() }
        if state.isEmpty(hasRows: hasHits) {
            Text("No thread matches \u{201C}\(query)\u{201D}.")
                .foregroundStyle(Color.textSecondary)
                .listRowSeparator(.hidden)
                .listRowBackground(Color.clear)
        } else if state.isPending(hasRows: hasHits) {
            LoadPending("Searching…")
        } else if state.isUpdating(hasRows: hasHits) {
            LoadUpdating()
        }
        ForEach(open, id: \.0) { name, hits in
            Section {
                ForEach(hits) { thread in
                    let tag = ChatSelection(name, .thread(thread.id))
                    ThreadRowView(thread: thread, selected: place == .chat && selection == tag, last: thread.id == hits.last?.id,
                                  marksReminder: ThreadListStyle.stored(styleRaw) == .latest)
                        .tag(tag)
                        .help(thread.title)
                        .listRowInsets(SidebarMetrics.threadInsets)
                        .listRowSeparator(.hidden)
                        .listRowBackground(rowFill(selected: place == .chat && selection == tag))
                }
            } header: {
                Text(name).font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary)
            }
        }
        if !closed.isEmpty, let openArchived {
            Section {
                ForEach(closed, id: \.1.id) { name, chat in
                    Button { openArchived(ArchivedRoute(instance: name, cid: chat.id)) } label: {
                        ArchivedChatRow(chat: chat, instance: store.instances.count > 1 ? name : nil)
                    }
                    .buttonStyle(.plain)
                    .listRowInsets(SidebarMetrics.rowInsets)
                    .listRowSeparator(.hidden)
                    .listRowBackground(Color.clear)
                }
            } header: {
                Text("Archived").font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary)
            }
        }
    }

    private var searchInstances: [String] { store.instances.map(\.name).sorted() }

    private func searchFailures(_ reads: [ReadState]) -> [String: String] {
        var failures = Dictionary(uniqueKeysWithValues: zip(searchInstances, reads).compactMap { name, read in
            read.failure.map { (name, $0) }
        })
        failures[""] = store.listRead.failure
        return failures
    }

    private func retrySearch() async {
        async let archives: Void = loadArchived(reset: false)
        if store.listRead.failure != nil { await store.refresh() }
        await store.refreshMovedThreads(all: true)
        await archives
    }

    private func loadArchived(reset: Bool) async {
        archiveGeneration += 1
        let generation = archiveGeneration
        if reset {
            archived = [:]
            archiveReads = [:]
        }
        let client = store.client
        await withTaskGroup(of: (String, [ChatSummary]?, String?).self) { group in
            for name in searchInstances {
                group.addTask {
                    do { return (name, try await client.chats(name).chats, nil) }
                    catch { return (name, nil, APIError.from(error)?.message) }
                }
            }
            for await (name, chats, failure) in group {
                guard !Task.isCancelled, generation == archiveGeneration else { return }
                if let chats {
                    archived[name] = chats
                    archiveReads[name, default: ReadState()].succeed()
                } else if let failure {
                    archiveReads[name, default: ReadState()].fail(failure)
                }
            }
        }
    }

    private func threadRow(_ name: String, _ thread: ThreadRow, in group: ThreadGroup?, home: Bool,
                           last: Bool) -> some View {
        threadRowBody(name, thread, in: group, last: last)
            .modifier(ThreadRowRole(tag: ChatSelection(name, .thread(thread.id)), home: home, selection: $selection))
    }

    @ViewBuilder private func threadRowLeaf(_ name: String, _ thread: ThreadRow, in group: ThreadGroup?,
                                            last: Bool) -> some View {
        let tag = ChatSelection(name, .thread(thread.id))
        if group == nil {
            CoworkRow(thread: thread,
                      instance: SidebarCowork.rows(in: store, today: todayCowork).count > 1 ? name : nil)
        } else {
            ThreadRowView(thread: thread, selected: place == .chat && selection == tag, last: last,
                          marksReminder: group?.custom != nil || group == .other || group == .latest)
        }
    }

    private func threadRowBody(_ name: String, _ thread: ThreadRow, in group: ThreadGroup?, last: Bool) -> some View {
        let tag = ChatSelection(name, .thread(thread.id))
        return threadRowLeaf(name, thread, in: group, last: last)
            #if os(macOS)
            .itemProvider {
                group != nil && group != .latest && store.supportsGroups(name) ? ThreadDrag.provider(name, thread.id) : nil
            }
            #endif
            .help(thread.title)
            .listRowInsets(group == nil ? SidebarMetrics.rowInsets : SidebarMetrics.threadInsets)
            .listRowSeparator(.hidden)
            .listRowBackground(rowFill(selected: place == .chat && selection == tag))
            .contextMenu {
                Text(thread.title)
                if let openInTab { Button("Open in New Tab") { openInTab(tag) } }
                pinButton(name, thread)
                MoveToGroupMenu(instance: name, thread: thread.id, actions: groupActions)
                moveThreadMenu(name, thread, in: group)
                Button("Rename…") { newTitle = thread.title; renaming = tag }
                Button { closeThread(name, thread.id) } label: { Label("Archive Thread", systemImage: "archivebox") }
            } preview: {
                Text(thread.title).padding().fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityAction(named: thread.isPinned ? "Unpin" : "Pin to Top") { setPin(name, thread) }
            .accessibilityActions {
                MoveToGroupMenu(instance: name, thread: thread.id, actions: groupActions)
                moveThreadMenu(name, thread, in: group)
            }
            .accessibilityAction(named: "Rename") { newTitle = thread.title; renaming = tag }
            .accessibilityAction(named: "Archive Thread") { closeThread(name, thread.id) }
            #if os(iOS)
            .swipeActions(edge: .leading, allowsFullSwipe: true) {
                Button { setPin(name, thread) } label: {
                    Label(thread.isPinned ? "Unpin" : "Pin", systemImage: thread.isPinned ? "pin.slash" : "pin")
                }
                .tint(Color.brand)
            }
            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                Button { closeThread(name, thread.id) } label: { Label("Archive", systemImage: "archivebox") }
            }
            #endif
    }

    private func pinButton(_ name: String, _ thread: ThreadRow) -> some View {
        Button { setPin(name, thread) } label: {
            Label(thread.isPinned ? "Unpin" : "Pin to Top", systemImage: thread.isPinned ? "pin.slash" : "pin")
        }
        .disabled(store.moving.contains(name))
    }

    private func setPin(_ name: String, _ thread: ThreadRow) {
        Task { await store.setThreadPin(name, id: thread.id, pinned: !thread.isPinned) }
        selectionHaptic()
    }

    /// Move to Top / Up / Down for an unpinned thread (not one of an upcoming event), and Sort by Last Update once the
    /// threads are in hand order.
    @ViewBuilder private func moveThreadMenu(_ name: String, _ thread: ThreadRow, in group: ThreadGroup?) -> some View {
        if ThreadListStyle.stored(styleRaw) == .groups, let list = store.threads(name), !store.moving.contains(name) {
            if let group {
                let groups = shownGroups(list)
                if groups.move(thread.id, by: -1, in: group) != nil {
                    Button("Move to Top") { moveThread(name, groups.move(thread.id, by: nil, in: group)) }
                    Button("Move Up") { moveThread(name, groups.move(thread.id, by: -1, in: group)) }
                }
                if groups.move(thread.id, by: 1, in: group) != nil {
                    Button("Move Down") { moveThread(name, groups.move(thread.id, by: 1, in: group)) }
                }
            }
            if list.isHandOrdered {
                Button("Sort by Last Update") { Task { await store.sortThreadsByUpdate(name) } }
            }
        }
    }

    private func moveThread(_ name: String, _ move: ThreadsResponse.Move?) {
        guard let move else { return }
        Task { await store.moveThread(name, id: move.id, after: move.after) }
        selectionHaptic()
    }

    @ViewBuilder private func moveInstanceMenu(_ name: String) -> some View {
        let moves = SidebarMoveAvailability(id: name, ids: store.instances.map(\.name))
        if moves.up {
            Button("Move to Top") { moveInstance(name, offset: nil) }
            Button("Move Up") { moveInstance(name, offset: -1) }
        }
        if moves.down { Button("Move Down") { moveInstance(name, offset: 1) } }
    }

    private func newThread(_ name: String) {
        Task { await store.newThread(name) { selection = ChatSelection(name, $0) } }
    }

    private func newThread(_ name: String, in group: CustomThreadGroup) {
        ThreadGroupFolding.set(name, .custom(group), folded: false)
        Task {
            await store.newThread(name, group: group.id, opened: { selection = ChatSelection(name, $0) },
                                  refused: { groupActions.refusal = $0.message })
        }
    }

    /// An empty thread closes at once: there is no conversation to end and no journal to write up, so nothing to confirm.
    /// The server closes it only while it is still empty; if something came in since the list was read, this asks.
    /// The thread on screen hands the screen to the instance's Main first: its row went from under an open swipe
    /// action otherwise, and the list crashed (UICollectionView "invalid number of items", 2026-11-25).
    /// With Settings' "Ask before archiving a thread" off, nothing asks.
    private func closeThread(_ name: String, _ id: String) {
        let tag = ChatSelection(name, .thread(id))
        let empty = store.threads(name)?.threads.first(where: { $0.id == id })?.closeNeedsConfirmation == false
        guard empty || !CloseConfirmation.asks else {
            closing = tag
            return
        }
        let main = ChatSelection(name, store.defaultRef(name)), shown = selection == tag
        if shown { selection = main }
        Task {
            if empty, await store.chat(name, .thread(id)).endIfEmpty() { return }
            if CloseConfirmation.asks {
                closing = tag
            } else if await store.end(tag) == nil, shown, selection == main {
                selection = tag            // not ended (it is replying, say): back to it
            }
        }
    }

    /// The row goes at once (the store hides a thread being ended), so the screen leaves it at once too, as an
    /// unasked close does: a selection on a row no longer listed crashed the iOS list (2026-11-25). An end that is
    /// refused brings the row back, and the screen with it if nothing else was chosen meanwhile.
    private func end(_ thread: ChatSelection) {
        let main = ChatSelection(thread.instance, store.defaultRef(thread.instance)), shown = selection == thread
        if shown, thread.ref != main.ref { selection = main }
        Task {
            if await store.end(thread) == nil, shown, selection == main, case .thread = thread.ref {
                selection = thread
            }
        }
    }

    private func moveInstance(_ name: String, offset: Int?) {
        moveItem(name, ids: store.instances.map(\.name), offset: offset) { id, after in
            Task { await store.moveInstance(id, after: after) }
        }
    }

    private func moveItem(_ id: String, ids: [String], offset: Int?, apply: (String, String?) -> Void) {
        guard let index = ids.firstIndex(of: id) else { return }
        let target = offset.map { index + $0 } ?? 0
        guard ids.indices.contains(target), target != index else { return }
        let remaining = ids.filter { $0 != id }
        apply(id, target == 0 ? nil : remaining[target - 1])
        selectionHaptic()
    }

    private func selectionHaptic() {
        #if os(iOS)
        UISelectionFeedbackGenerator().selectionChanged()
        #endif
    }

    private var title: String { store.badge > 0 ? "SHAFT (\(store.badge))" : "SHAFT" }

    private func rowFill(selected: Bool) -> some View {
        #if os(macOS)
        RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
            .fill(selected ? Color.rowSelected : Color.clear)
        #else
        RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
            .fill(selected ? Color.rowSelected : Color.clear)
            .padding(.horizontal, Design.Space.s8)
        #endif
    }
}

/// The row a thread is selected by (its home section's), or another place it is listed in, which a click opens. A
/// modifier, so the row's long type is in the list once: in both branches of an `if` it doubled the first drawing of
/// the sidebar (2026-12-18).
private struct ThreadRowRole: ViewModifier {
    let tag: ChatSelection
    let home: Bool
    @Binding var selection: ChatSelection?

    func body(content: Content) -> some View {
        if home {
            content.tag(tag)
        } else {
            content.contentShape(Rectangle())
                .onTapGesture {
                    UXLog.shared.record(.control, "row", at: UXPlace(file: #fileID, line: #line, function: #function),
                                        ["list": .word("sidebar")])
                    selection = tag
                }
                .selectionDisabled()
                .accessibilityAddTraits(.isButton)
        }
    }
}

/// The Mac's Open in New Tab on a section's row; elsewhere the row has no menu.
private struct PlaceRowMenu: ViewModifier {
    let place: SidebarPlace
    let openInTab: ((SidebarPlace) -> Void)?

    func body(content: Content) -> some View {
        if let openInTab {
            content.contextMenu { Button("Open in New Tab") { openInTab(place) } }
        } else {
            content
        }
    }
}

/// A pinned artifact's or document's row in the sidebar (§10.9, §10.5.2): its mark, its title, its instance; a dot when
/// it changed since the operator last looked.
struct PinnedRowView: View {
    let pin: SidebarPin
    var changed = false

    private var kind: String { pin.kind == .document ? "document" : "artifact" }

    var body: some View {
        HStack(spacing: SidebarMetrics.stateGap) {
            Image(systemName: pin.kind == .document ? "doc.text" : "chart.bar.doc.horizontal")
                .font(.system(size: 12))
                .foregroundStyle(Color.brand)
                .frame(width: SidebarMetrics.state)
                .accessibilityHidden(true)
            Text(pin.title).font(.subheadline).fontWeight(changed ? .bold : .medium).lineLimit(1)
                .layoutPriority(1)
            Spacer(minLength: 4)
            // Give the instance name more room so a long title truncates first.
            #if os(iOS)
            Text(pin.instance).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                .lineLimit(1)
                .layoutPriority(2)
            UnreadDotSlot(unread: changed)          // as a thread's: the instance names in one column, dot or not
            #else
            if changed { Circle().fill(Color.brand).frame(width: 6, height: 6) }
            Text(pin.instance).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                .lineLimit(1)
                .layoutPriority(2)
            #endif
        }
        .foregroundStyle(Color.textPrimary)
        .padding(.trailing, SidebarMetrics.threadTrailing)
        .contentShape(Rectangle())
        #if os(macOS)
        .frame(minHeight: 24)
        #else
        .frame(minHeight: 44)
        #endif
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(changed ? "\(pin.title), \(kind) of \(pin.instance), changed since you looked"
                                    : "\(pin.title), \(kind) of \(pin.instance)")
        .accessibilityAddTraits(.isButton)
    }
}

/// An unread (or changed) dot in a slot that stays when there is none, so what sits before it keeps its column.
struct UnreadDotSlot: View {
    let unread: Bool
    var body: some View {
        Circle().fill(unread ? Color.brand : Color.clear).frame(width: 6, height: 6).accessibilityHidden(true)
    }
}

struct ThreadRowView: View {
    let thread: ThreadRow
    var selected = false
    var last = false
    /// Say a reminder's thread is one, where its section's name does not (in a group of the operator's).
    var marksReminder = false

    var body: some View {
        HStack(spacing: SidebarMetrics.stateGap) {
            ConversationStateMark(state: thread.state, waiting: thread.waiting, failed: thread.failed == true)
                .font(.system(size: 13))
                .scaleEffect(0.85)
                .frame(width: SidebarMetrics.state)
            if let event = thread.event {
                Image(systemName: "calendar").font(.system(size: 9)).foregroundStyle(Color.textSecondary)
                    .opacity(event.cancelled == true ? 0.5 : 1)
                    .accessibilityHidden(true)
            } else if marksReminder, thread.kind == .reminder {
                Image(systemName: "bell").font(.system(size: 9)).foregroundStyle(Color.textSecondary)
                    .accessibilityHidden(true)
            }
            Text(thread.title).font(.subheadline).fontWeight(thread.unread ? .bold : .medium)
                .strikethrough(thread.event?.cancelled == true)
                .lineLimit(1)
                .layoutPriority(1)
            if thread.isPinned {
                Image(systemName: "pin.fill").font(.system(size: 9)).foregroundStyle(Color.textSecondary)
                    .rotationEffect(.degrees(45)).accessibilityHidden(true)
            }
            Spacer(minLength: 4)
            #if os(macOS)
            if thread.unread { Circle().fill(Color.brand).frame(width: 6, height: 6) }
            #endif
            // Never squeezed, on iOS too: the title's layout priority wrapped it one character per line on iPad.
            if let event = thread.event, event.upcoming() {
                Text(SidebarStamp.eventTime(event.start)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    .fixedSize()
            } else if let last = thread.shownTime {
                Text(SidebarStamp.text(last)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    .fixedSize()
            }
            #if os(iOS)
            UnreadDotSlot(unread: thread.unread)    // kept when read: the times in one column (2026-12-17)
            #endif
        }
        .foregroundStyle(Color.textPrimary)
        .padding(.trailing, SidebarMetrics.threadTrailing)
        #if os(macOS)
        .frame(minHeight: 28)
        #else
        .frame(minHeight: 44)
        #endif
        .background(alignment: .leading) {
            ThreadRail(selected: selected, last: last, showsMark: ConversationStateMark.shows(
                state: thread.state, waiting: thread.waiting, failed: thread.failed == true
            ))
            .frame(width: SidebarMetrics.state)
            .padding(.vertical, -SidebarMetrics.railBleed)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(SidebarRowLabels.thread(thread))
    }
}

/// A thread group's header under an instance: on the threads' rail, its name in small capitals, its count, a chevron.
struct ThreadGroupHeaderView: View {
    let group: ThreadGroup
    let count: Int
    let folded: Bool
    var unread = false

    var body: some View {
        HStack(spacing: SidebarMetrics.stateGap) {
            Color.clear.frame(width: SidebarMetrics.state)
            Text(group.title.uppercased())
                .font(.caption2.weight(.semibold))
                .tracking(0.4)
                .foregroundStyle(Color.textSecondary)
            Text("\(count)").font(.caption2).foregroundStyle(Color.textTertiary)
            if unread { Circle().fill(Color.brand).frame(width: 5, height: 5) }
            Spacer(minLength: 4)
            Image(systemName: "chevron.right")
                .font(.system(size: 9, weight: .semibold))
                .foregroundStyle(Color.textTertiary)
                .rotationEffect(.degrees(folded ? 0 : 90))
                #if os(iOS)
                // Centred where the instance's own chevron is, in a slot as wide: it sat 15 pt right of it (2026-12-17).
                .frame(width: SidebarMetrics.chevron)
                #endif
        }
        #if os(macOS)
        .padding(.trailing, SidebarMetrics.threadTrailing)
        #endif
        #if os(macOS)
        .frame(minHeight: 22)
        #else
        .frame(minHeight: 32)
        #endif
        .contentShape(Rectangle())
        .background(alignment: .leading) {
            ThreadRail(selected: false, last: false, showsMark: false)
                .frame(width: SidebarMetrics.state)
                .padding(.vertical, -SidebarMetrics.railBleed)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
    }
}

/// The name of a group of the operator's on the threads' rail, as he wrote it; the number of its threads with unread
/// messages; a chevron.
struct CustomGroupHeaderView: View {
    let name: String
    let unread: Int
    let folded: Bool

    var body: some View {
        HStack(spacing: SidebarMetrics.stateGap) {
            Color.clear.frame(width: SidebarMetrics.state)
            Text(name).font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary).lineLimit(1)
            Image(systemName: "chevron.right")
                .font(.system(size: 9, weight: .semibold))
                .foregroundStyle(Color.textTertiary)
                .rotationEffect(.degrees(folded ? 0 : 90))
            Spacer(minLength: 4)
            if unread > 0 {
                Text("\(unread)").font(.caption2.weight(.semibold)).foregroundStyle(Color.textPrimary)
                    .padding(.horizontal, 6).background(Color.rowSelected, in: Capsule())
            }
        }
        #if os(macOS)
        .frame(minHeight: 24)
        #else
        .frame(minHeight: 44)
        #endif
        .contentShape(Rectangle())
        .background(alignment: .leading) {
            ThreadRail(selected: false, last: false, showsMark: false)
                .frame(width: SidebarMetrics.state)
                .padding(.vertical, -SidebarMetrics.railBleed)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
    }
}

/// The Archive row closing an instance's threads.
struct ThreadArchiveRowView: View {
    var body: some View {
        HStack(spacing: SidebarMetrics.stateGap) {
            Image(systemName: "tray.full").font(.system(size: 10)).foregroundStyle(Color.textSecondary)
                .frame(width: SidebarMetrics.state)
            Text("Archived threads").font(.subheadline).foregroundStyle(Color.textSecondary)
            Spacer(minLength: 4)
        }
        .padding(.trailing, SidebarMetrics.threadTrailing)
        #if os(macOS)
        .frame(minHeight: 28)
        #else
        .frame(minHeight: 44)
        #endif
        .contentShape(Rectangle())
        .background(alignment: .leading) {
            ThreadRail(selected: false, last: true, showsMark: true)
                .frame(width: SidebarMetrics.state)
                .padding(.vertical, -SidebarMetrics.railBleed)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
    }
}

private struct ThreadRail: View {
    let selected: Bool
    let last: Bool
    let showsMark: Bool

    var body: some View {
        GeometryReader { row in
            let height = row.size.height
            let half = height / 2
            let markClearance = ConversationStateMark.boxSize / 2 + 3
            let splitLength = max(0, half - markClearance)
            VStack(spacing: 0) {
                segment.frame(height: showsMark ? splitLength : (last ? half : height))
                if showsMark && !last {
                    Spacer(minLength: 0)
                    segment.frame(height: splitLength)
                }
            }
            .frame(maxWidth: .infinity)
        }
    }

    /// Opaque on iOS: consecutive rows' rails overlap by their bleed, and a translucent grey darkened each joint into a
    /// dash (iPad, 2026-12-17). Half the tertiary grey over the sidebar's own fill looks as it did.
    #if os(iOS)
    private static let grey = Color.elevated.mix(with: Color.textTertiary, by: 0.5)
    #else
    private static let grey = Color.textTertiary.opacity(0.5)      // over the Mac sidebar's material
    #endif

    private var segment: some View {
        Capsule()
            .fill(selected ? Color.brand : Self.grey)
            .frame(width: selected ? 2 : 1.5)
    }
}

#if os(macOS)
/// A Mac sidebar paints the selected row itself, in the accent, with its text turned to the selection's colours, and no
/// SwiftUI modifier turns that off: its table keeps the selection and the arrow keys, and `rowFill` is all that shows.
struct QuietListSelection: NSViewRepresentable {
    func makeNSView(context: Context) -> Finder { Finder() }
    func updateNSView(_ view: Finder, context: Context) { view.apply() }

    final class Finder: NSView {
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            apply()
            DispatchQueue.main.async { [weak self] in self?.apply() }       // the table may be added after this view
        }

        func apply() {
            var ancestor = superview
            while let view = ancestor {
                if let table = Self.table(in: view) {
                    table.selectionHighlightStyle = .none
                    return
                }
                ancestor = view.superview
            }
        }

        private static func table(in view: NSView) -> NSTableView? {
            if let table = view as? NSTableView { return table }
            for child in view.subviews {
                if let table = table(in: child) { return table }
            }
            return nil
        }
    }
}
#endif


/// Allow Notifications when the system has not asked yet, the system's notification settings when it was refused,
/// Register Again when allowed with no push token (2026-11-27: "Notifications are not allowed" with no way to change
/// it from SHAFT).
struct NotificationPermissionRow: View {
    let model: AppModel
    @Environment(\.openURL) private var openURL

    var body: some View {
        Group {
            switch model.notificationAuthorization {
            case .notDetermined:
                Button("Allow Notifications") { Task { await model.enableNotifications() } }
            case .denied:
                Button("Open Notification Settings") {
                    if let url = Self.settingsURL { openURL(url) }
                }
                Text("Notifications are off for SHAFT in the system's settings: turn them on there, then come back.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            case .authorized, .provisional, .ephemeral:
                if model.pushError != nil {
                    Button("Register Again") { Task { await model.enableNotifications() } }
                }
                #if os(iOS)
                if model.timeSensitiveSetting == .disabled {
                    Button("Allow Time Sensitive Notifications") {
                        if let url = Self.settingsURL { openURL(url) }
                    }
                    Text("Urgent alerts you ask for in chat can pass a Focus once Time Sensitive Notifications are on here and allowed in Settings → Focus.")
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                }
                #endif
            default:
                EmptyView()
            }
        }
        .foregroundStyle(Color.brand)
        .task { await model.refreshNotificationAuthorization() }
        #if os(macOS)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.refreshNotificationAuthorization() }
        }
        #else
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            Task { await model.refreshNotificationAuthorization() }
        }
        #endif
    }

    static var settingsURL: URL? {
        #if os(macOS)
        URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id="
            + (Bundle.main.bundleIdentifier ?? ""))
        #else
        URL(string: UIApplication.openNotificationSettingsURLString)
        #endif
    }
}

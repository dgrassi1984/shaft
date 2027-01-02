import SHAFTKit
import SwiftUI

/// The app's Settings, one pane per job: a sidebar of panes beside the pane open on the Mac (the Settings window, ⌘,)
/// and on a wide iPad; in compact layouts the same list pushes each pane, as the system's Settings
/// app does.
enum SettingsPane: String, CaseIterable, Identifiable {
    case general, appearance, notifications
    #if os(macOS)
    case permissions
    #endif
    case meetings, instances, server, supervisor, serverKeys, device, location
    #if os(macOS)
    case commands
    #endif
    case remarkable, contacts

    #if os(macOS)
    case cowork
    #endif

    var id: String { rawValue }

    var uxName: UXWord {
        switch self {
        case .general: "settings.general"
        case .appearance: "settings.appearance"
        case .notifications: "settings.notifications"
        #if os(macOS)
        case .permissions: "settings.permissions"
        #endif
        case .meetings: "settings.meetings"
        case .instances: "settings.instances"
        case .server: "settings.server"
        case .supervisor: "settings.supervisor"
        case .device: "settings.device"
        case .location: "settings.location"
        #if os(macOS)
        case .commands: "settings.commands"
        #endif
        case .remarkable: "settings.remarkable"
        case .contacts: "settings.contacts"
        case .serverKeys: "settings.server.keys"
        #if os(macOS)
        case .cowork: "settings.cowork"
        #endif
        }
    }

    /// The pane open in the Mac's Settings window, kept for the next time it opens.
    static let storageKey = "settings.pane"

    var title: LocalizedStringKey {
        switch self {
        case .general: "General"
        case .appearance: "Appearance"
        case .notifications: "Notifications"
        #if os(macOS)
        case .permissions: "Permissions"
        #endif
        case .meetings: "Meetings"
        #if os(macOS)
        case .cowork: "Co-work"
        #endif
        case .instances: "Instances"
        case .server: "Server"
        case .supervisor: "Supervisor"
        case .serverKeys: "Server keys"
        case .device: "This device"
        case .location: "Location"
        #if os(macOS)
        case .commands: "Commands"
        #endif
        case .remarkable: "reMarkable"
        case .contacts: "Contacts"
        }
    }

    /// The pane's title as a plain string: the window's title and what search matches.
    var name: String {
        switch self {
        case .general: String(localized: "General")
        case .appearance: String(localized: "Appearance")
        case .notifications: String(localized: "Notifications")
        #if os(macOS)
        case .permissions: String(localized: "Permissions")
        #endif
        case .meetings: String(localized: "Meetings")
        #if os(macOS)
        case .cowork: String(localized: "Co-work")
        #endif
        case .instances: String(localized: "Instances")
        case .server: String(localized: "Server")
        case .supervisor: String(localized: "Supervisor")
        case .serverKeys: String(localized: "Server keys")
        case .device: String(localized: "This device")
        case .location: String(localized: "Location")
        #if os(macOS)
        case .commands: String(localized: "Commands")
        #endif
        case .remarkable: String(localized: "reMarkable")
        case .contacts: String(localized: "Contacts")
        }
    }

    var symbol: String {
        switch self {
        case .general: "gearshape.fill"
        case .appearance: "textformat.size"
        case .notifications: "bell.badge.fill"
        #if os(macOS)
        case .permissions: "hand.raised.fill"
        #endif
        case .meetings: "waveform"
        #if os(macOS)
        case .cowork: "ear"
        #endif
        case .instances: "square.stack.3d.up.fill"
        case .server: "server.rack"
        case .supervisor: "slider.horizontal.3"
        case .serverKeys: "key.fill"
        case .device: "laptopcomputer.and.iphone"
        case .location: "location.fill"
        #if os(macOS)
        case .commands: "terminal.fill"
        #endif
        case .remarkable: "pencil.and.scribble"
        case .contacts: "person.crop.rectangle.stack.fill"
        }
    }

    /// The tile behind the pane's symbol, as the system's Settings colours its panes.
    var tint: Color {
        switch self {
        case .general: .gray
        case .appearance: .blue
        case .notifications: .red
        #if os(macOS)
        case .permissions: .blue
        #endif
        case .meetings: .purple
        #if os(macOS)
        case .cowork: .teal
        #endif
        case .instances: .orange
        case .server: .green
        case .supervisor: .teal
        case .serverKeys: .yellow
        case .device: .indigo
        case .location: .blue
        #if os(macOS)
        case .commands: .gray
        #endif
        case .remarkable: .teal
        case .contacts: .indigo
        }
    }

    /// What search finds the pane by, besides its title: the names of what it holds.
    var keywords: [String] {
        switch self {
        case .general: ["version", "updates", "update", "privacy", "policy", "about", "sparkle",
                        "close", "thread", "confirm", "ask", "dictation", "refine", "whisper",
                        "log", "logging", "interactions", "usage", "telemetry"]
        case .appearance: ["theme", "dark", "light", "text", "size", "font", "typeface", "serif", "rounded", "width",
                           "column", "spacing", "compact", "roomy"]
        case .notifications: ["push", "alerts", "permission", "apns", "quiet", "hours", "silence", "night",
                              "digest", "summary", "limit", "budget", "do not disturb"]
        #if os(macOS)
        case .permissions: ["permission", "privacy", "microphone", "speech", "screen", "audio", "location",
                            "reminders", "full disk", "network", "allow"]
        #endif
        case .meetings: ["record", "recording", "calendar", "call", "zoom", "teams", "meet", "suggest", "popup",
                     "stop", "silence", "longest", "limit", "duration"]
        #if os(macOS)
        case .cowork: ["microphone", "voice", "dictation", "shortcuts", "hold to talk"]
        #endif
        case .instances: ["paused", "pause", "resume", "hidden", "new", "create", "add", "delete", "remove", "backend",
                          "model"]
        case .server: ["services", "restart", "api", "scheduler", "deploy", "update server", "address", "tailnet",
                       "iphone", "ipad", "phone", "tailscale", "demo"]
        case .supervisor: ["settings", "tailnet", "grants", "judge", "models", "knobs", "env"]
        case .serverKeys: ["keys", "token", "env", "api key", "secret"]
        case .device: ["pairing", "unpair", "forget", "name", "demo", "leave"]
        case .location: ["share", "permission", "places", "gps"]
        #if os(macOS)
        case .commands: ["terminal", "shell", "command", "run", "remote"]
        #endif
        case .remarkable: ["tablet", "pair", "documents", "handwriting"]
        case .contacts: ["invite", "pair", "mailbox", "compare", "block"]
        }
    }

    func matches(_ query: String) -> Bool {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return true }
        return ([name] + keywords).contains { $0.localizedStandardContains(query) }
    }
}

struct SettingsView: View {
    /// Nil before the Mac is paired.
    let session: SHAFTSession?
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    #if os(macOS)
    @AppStorage(SettingsPane.storageKey) private var rawPane = SettingsPane.general.rawValue
    @Environment(\.serverKeys) private var serverKeys
    @Environment(\.coworkSession) private var cowork
    @Environment(MacCommandHost.self) private var macCommands: MacCommandHost?
    #else
    @Environment(\.horizontalSizeClass) private var sizeClass
    @State private var pane: SettingsPane?
    #endif

    /// The panes this session has, in order.
    private var panes: [SettingsPane] {
        guard let session, session.isPaired else {
            #if os(macOS)
            return [.general, .appearance, .permissions]
            #else
            return [.general, .appearance]
            #endif
        }
        return SettingsPane.allCases.filter { pane in
            switch pane {
            case .instances, .supervisor: !session.isDemo
            #if os(macOS)
            case .cowork: !session.isDemo && cowork != nil
            case .commands: !session.isDemo && macCommands != nil
            #endif
            case .location, .remarkable: !session.isDemo
            case .serverKeys:
                #if os(macOS)
                serverKeys?.reach == .here
                #else
                false
                #endif
            default: true
            }
        }
    }

    #if os(macOS)
    private var permissionServerIsHere: Bool? {
        switch serverKeys?.reach {
        case .here: true
        case .elsewhere: false
        case .unknown: nil
        case nil: session?.credential.map { PairingLoss.isLoopback($0.baseURL) } ?? false
        }
    }
    #endif

    private var selection: Binding<SettingsPane?> {
        #if os(macOS)
        Binding(get: {
            let stored = SettingsPane(rawValue: rawPane) ?? .general
            return panes.contains(stored) ? stored : .general
        }, set: { if let pane = $0 { rawPane = pane.rawValue } })
        #else
        $pane
        #endif
    }

    var body: some View {
        NavigationSplitView {
            sidebar
        } detail: {
            NavigationStack {
                if let pane = selection.wrappedValue {
                    detail(pane)
                } else {
                    MarkMessage("Settings", message: Text("Choose a section."))
                        #if os(iOS)
                        .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
                        #endif
                }
            }
        }
        .navigationSplitViewStyle(.balanced)
        #if os(macOS)
        .frame(minWidth: 680, idealWidth: 760, maxWidth: .infinity, minHeight: 460, idealHeight: 560,
               maxHeight: .infinity)
        // Server keys over a tailnet pairing: shown once this Mac is found to run that server (ServerKeys.resolve).
        .task(id: serverKeys.map(ObjectIdentifier.init)) { await serverKeys?.resolve() }
        #else
        .onChange(of: sizeClass, initial: true) {
            if sizeClass == .regular, pane == nil { pane = panes.first { $0.matches(query) } }
        }
        #endif
        .onDisappear {
            if let services = session?.store?.services, services.restarting.contains("scheduler"),
               !services.restarting.contains("api") { services.stop() }
        }
    }

    private var sidebar: some View {
        let shown = panes.filter { $0.matches(query) }
        let rowSelection = selection.uxRows("settings") { $1 != nil && $1 != $0 }
        return List(selection: rowSelection) {
            ForEach(shown) { pane in
                NavigationLink(value: pane) { SettingsPaneLabel(pane: pane) }
            }
            if shown.isEmpty {
                Text("No results for “\(query)”").foregroundStyle(Color.textSecondary)
            }
        }
        .uxScreen("settings")
        .uxSearchable(text: $query, placement: .sidebar, prompt: Text("Search"))
        #if os(macOS)
        // Settings keeps its sidebar: nothing to hide it with.
        .toolbar(removing: .sidebarToggle)
        .navigationSplitViewColumnWidth(min: 190, ideal: 215, max: 260)
        .onSubmit(of: .search) { if let first = shown.first { rowSelection.wrappedValue = first } }
        #else
        .scrollContentBackground(.hidden)
        .background(Color.canvas.ignoresSafeArea())
        .navigationTitle("Settings")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if sizeClass == .compact {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
        #endif
    }

    @ViewBuilder
    private func detail(_ pane: SettingsPane) -> some View {
        Group {
            switch pane {
            case .general: GeneralPane(session: session)
            case .appearance: AppearancePane()
            case .notifications:
                if let session, let store = session.store {
                    NotificationsPane(session: session, client: store.client).id(ObjectIdentifier(store))
                }
            #if os(macOS)
            case .permissions:
                PermissionsPane(serverIsHere: permissionServerIsHere)
            #endif
            case .meetings:
                #if os(macOS)
                MeetingsSettingsPane()
                #else
                MeetingEndSettings().settingsForm()
                #endif
            #if os(macOS)
            case .cowork:
                if let cowork, let store = session?.store { CoworkSettingsPane(session: cowork, store: store) }
            #endif
            case .instances: if let session { InstancesPane(session: session) }
            case .server: if let session { ServerPane(session: session) }
            case .supervisor:
                if let session, session.isPaired, !session.isDemo, let store = session.store {
                    SupervisorSettingsPane(client: store.client).id(ObjectIdentifier(store))
                }
            case .serverKeys:
                #if os(macOS)
                if let serverKeys {
                    ServerKeysSection(keys: serverKeys)
                        .settingsForm()
                        .task(id: serverKeys.reach) { if serverKeys.reach == .here { await serverKeys.load() } }
                        .id(ObjectIdentifier(serverKeys))
                }
                #else
                EmptyView()
                #endif
            case .device: if let session { DevicePane(session: session) }
            case .location: if session?.isPaired == true, session?.isDemo == false { LocationSettingsPane() }
            #if os(macOS)
            case .commands:
                if let macCommands, let store = session?.store { MacCommandsPane(host: macCommands, store: store) }
            #endif
            case .remarkable:
                if let store = session?.store {
                    RemarkableSettingsPane(client: store.client).id(ObjectIdentifier(store))
                }
            case .contacts:
                if let session, let store = session.store {
                    ContactsSettingsPane(instances: store, isDemo: session.isDemo).id(ObjectIdentifier(store))
                }
            }
        }
        .uxScreen(pane.uxName)
        .navigationTitle(pane.name)
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        // Settings closes from any pane, as it did when it was one form.
        .toolbar {
            ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
        }
        #endif
    }

    /// The published app's privacy policy (apps/shaft/AppStore/site/privacy.html, served by publish-site.sh).
    static let privacyPolicy = URL(string: "https://dgrassi1984.github.io/shaft-app/privacy.html")!
}

/// A pane in the sidebar: its symbol on a coloured tile, then its title.
struct SettingsPaneLabel: View {
    let pane: SettingsPane

    var body: some View { SettingsTileLabel(title: pane.title, symbol: pane.symbol, tint: pane.tint) }
}

/// A settings sidebar's row, the app's or an instance's: a symbol on a coloured tile, as the system's Settings.
struct SettingsTileLabel: View {
    let title: LocalizedStringKey
    let symbol: String
    let tint: Color
    @ScaledMetric(relativeTo: .body) private var tile: CGFloat = {
        #if os(macOS)
        20
        #else
        29
        #endif
    }()

    var body: some View {
        Label {
            Text(title)
        } icon: {
            Image(systemName: symbol)
                .font(.system(size: tile * 0.55, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: tile, height: tile)
                .background(tint.gradient, in: RoundedRectangle(cornerRadius: tile * 0.24, style: .continuous))
                .accessibilityHidden(true)
        }
    }
}

extension View {
    /// A pane's grouped form on the app's canvas.
    func settingsForm() -> some View {
        Form { self }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
    }

    /// An action that is a form's row: text, as on iOS, where the Mac would draw a tinted pill in the row.
    @ViewBuilder
    func rowTextButton() -> some View {
        #if os(macOS)
        buttonStyle(.plain)
        #else
        self
        #endif
    }
}

// MARK: - Panes

/// The app itself: its version and privacy policy, and on the Mac its own updates (shown before pairing too).
private struct GeneralPane: View {
    let session: SHAFTSession?
    @AppStorage(CloseConfirmation.storageKey) private var confirmsClose = true
    @AppStorage(VoicePreferences.refineDictationKey) private var refineDictation = true
    @Bindable private var uxLog = UXLogControl.shared
    #if os(macOS)
    @Environment(\.appUpdates) private var updates
    #endif

    var body: some View {
        Group {
            #if os(macOS)
            Section { AppHeader() }
                .listRowBackground(Color.clear)
            #endif
            if let problem = session?.problem {
                Section { Text(problem).foregroundStyle(Color.danger) }
                    .listRowBackground(Color.elevated)
            }
            Section("App") {
                if let version = AppVersion.label(info: Bundle.main.infoDictionary) {
                    LabeledContent("Version", value: version)
                }
                // App Review asks for the privacy policy inside the app as well as on the listing.
                Link("Privacy policy", destination: SettingsView.privacyPolicy)
                    .foregroundStyle(Color.brand)
            }
            .listRowBackground(Color.elevated)
            if session?.isPaired == true, session?.isDemo == false {
                Section {
                    Toggle("Log everything", isOn: $uxLog.isOn)
                    if uxLog.isOn {
                        LabeledContent("Last sent") {
                            if let lastSent = uxLog.lastSent {
                                Text(lastSent, style: .relative)
                            } else {
                                Text("Not yet")
                            }
                        }
                        if uxLog.waiting > 0 {
                            LabeledContent("Waiting to be sent") { Text(uxLog.waiting.formatted()) }
                        }
                    }
                } header: {
                    Text("Interaction log")
                } footer: {
                    #if os(iOS)
                    Text("Records what you tap, the screens you open and how long things take, and sends it to your SHAFT server. Never what you write or say, names, or the content of chats and documents. CarPlay is included.")
                        .foregroundStyle(Color.textSecondary)
                    #else
                    Text("Records what you tap, the screens you open and how long things take, and sends it to your SHAFT server. Never what you write or say, names, or the content of chats and documents.")
                        .foregroundStyle(Color.textSecondary)
                    #endif
                }
                .listRowBackground(Color.elevated)
            }
            Section {
                Toggle("Ask before archiving a thread", isOn: $confirmsClose)
            } header: {
                Text("Threads")
            } footer: {
                Text("Off, Archive Thread archives it at once. You can reopen it from Archived threads.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
            Section {
                Toggle("Refine dictation on the server Mac", isOn: $refineDictation)
            } header: {
                Text("Dictation")
            } footer: {
                Text("When you stop dictating, sends the clip to your server Mac's speech model and replaces the on-device text if you have not edited it. Nothing is kept or logged.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
            #if os(macOS)
            Section {
                ShareMenuToggle()
            } header: {
                Text("Share menu", tableName: "ShareMenu")
            } footer: {
                ShareMenuToggle.explanation.foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
            if let updates {
                Section("Updates") { AppUpdatesRows(updates: updates) }
                    .listRowBackground(Color.elevated)
            }
            if session?.isPaired != true {
                Section {
                    Text("Pair this Mac in the SHAFT window first: the server's settings appear here then.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
            #endif
        }
        .settingsForm()
    }
}

#if os(macOS)
/// The app's icon, name and version at the head of General, as a Mac app's About shows them.
private struct AppHeader: View {
    var body: some View {
        HStack(spacing: Design.Space.s16) {
            Image(nsImage: NSApp.applicationIconImage)
                .resizable()
                .frame(width: 64, height: 64)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text("SHAFT").font(.title2.weight(.semibold)).foregroundStyle(Color.textPrimary)
                if let version = AppVersion.label(info: Bundle.main.infoDictionary) {
                    Text(version).font(.callout.monospacedDigit()).foregroundStyle(Color.textSecondary)
                        .textSelection(.enabled)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, Design.Space.s4)
    }
}
#endif

/// Paused instances, hidden from the sidebar, with Resume.
private struct InstancesPane: View {
    let session: SHAFTSession
    #if os(macOS)
    @Environment(\.addInstance) private var addInstance
    @Environment(\.serverKeys) private var serverKeys
    #endif
    @State private var busy: String?
    @State private var settingsOf: InstanceTarget?
    @State private var deleting: InstanceTarget?
    @State private var deleted: String?

    struct InstanceTarget: Identifiable {
        let name: String
        var id: String { name }
    }

    /// Every instance, running or paused, by name: the sidebar's rows and those it hides while paused.
    /// `allPaused`: listed by the server as "paused by you" while not paused on its own, which is the pause of every
    /// instance (`shaft pause` with no name): its own Pause would add an individual pause that outlives that one.
    private func rows(_ store: InstancesStore) -> [(name: String, paused: Bool, allPaused: Bool, detail: String)] {
        let paused = Set(store.paused.map(\.name))
        var rows = store.instances.filter { !paused.contains($0.name) }.map { row in
            let all = row.state == "paused by you"
            return (name: row.name, paused: false, allPaused: all,
                    detail: [all ? String(localized: "Paused with all instances") : row.state, row.model]
                        .filter { !$0.isEmpty && $0 != "?" }.joined(separator: " · "))
        }
        rows += store.paused.map { (name: $0.name, paused: true, allPaused: false, detail: String(localized: "Paused")) }
        return rows.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    var body: some View {
        Group {
            if let store = session.store {
                Section {
                    let all = rows(store)
                    LoadWarnings(store.listRead.failure) { await store.refresh() }
                    if store.listRead.isPending(hasRows: !all.isEmpty) {
                        LoadPending("Loading instances…")
                    } else if store.listRead.isUpdating(hasRows: !all.isEmpty) {
                        LoadUpdating()
                    } else if store.listRead.isEmpty(hasRows: !all.isEmpty) && store.error == nil {
                        Text("No instances yet.").foregroundStyle(Color.textSecondary)
                    }
                    ForEach(all, id: \.name) { row in
                        HStack(spacing: Design.Space.s12) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(row.name)
                                if !row.detail.isEmpty {
                                    Text(row.detail).font(.caption).foregroundStyle(Color.textSecondary).lineLimit(1)
                                }
                            }
                            Spacer()
                            if busy == row.name { ProgressView().controlSize(.small) }
                            if !row.allPaused {
                                Button(row.paused ? "Resume" : "Pause") { setPaused(store, row.name, !row.paused) }
                                    .foregroundStyle(Color.brand)
                                    .rowTextButton()
                                    .disabled(busy != nil)
                            }
                            Menu {
                                Button("Settings…") { settingsOf = InstanceTarget(name: row.name) }
                                #if os(macOS)
                                Divider()
                                Button("Delete…", role: .destructive) { deleting = InstanceTarget(name: row.name) }
                                    .disabled(serverKeys?.reach != .here)
                                #endif
                            } label: {
                                Image(systemName: "ellipsis.circle")
                            }
                            .menuStyle(.borderlessButton)
                            .fixedSize()
                            .accessibilityLabel("More for \(row.name)")
                        }
                    }
                    if let error = store.error, error.message != store.listRead.failure {
                        Text(error.message).font(.footnote).foregroundStyle(Color.danger)
                    }
                    if let deleted {
                        Text(deleted).font(.footnote).foregroundStyle(Color.textSecondary).textSelection(.enabled)
                    }
                } header: {
                    Text("Instances")
                } footer: {
                    Text(footer).foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
                #if os(macOS)
                if let addInstance {
                    Section {
                        Button("New Instance…", action: addInstance)
                    } footer: {
                        Text("Name it, pick its model and drive, then grant what it may read, in the main window.")
                            .foregroundStyle(Color.textSecondary)
                    }
                    .listRowBackground(Color.elevated)
                }
                #endif
            }
        }
        .settingsForm()
        .sheet(item: $settingsOf) { target in
            if let store = session.store {
                InstanceSettingsView(store: store.settings(target.name), services: store.services)
                    .environment(store)
                    .staysThroughQuit()
            }
        }
        #if os(macOS)
        .sheet(item: $deleting) { target in
            if let store = session.store, let serverKeys {
                DeleteInstanceSheet(name: target.name, keys: serverKeys) { said in
                    deleted = said
                    Task { await store.refresh() }
                }
                .uxScreen("settings.instance.delete")
            }
        }
        #endif
    }

    private var footer: String {
        var text = String(localized: "Paused instances are hidden from the sidebar. They still answer if you open their chat. Backend, model and the rest are in each instance's Settings.")
        #if os(macOS)
        if serverKeys?.reach == .elsewhere {
            text += " " + String(localized: "Delete an instance from the app on the Mac that runs SHAFT.")
        }
        #else
        text += " " + String(localized: "Create and delete instances from the app on the Mac that runs SHAFT.")
        #endif
        return text
    }

    private func setPaused(_ store: InstancesStore, _ name: String, _ paused: Bool) {
        busy = name
        Task {
            if paused { await store.pause(name) } else { await store.resume(name) }
            busy = nil
        }
    }
}

#if os(macOS)
/// Delete an instance: its name typed to confirm, then `POST /instances/<n>/delete` through this Mac's loopback client
/// (the route answers loopback only). The server stops what it runs, archives it (RESTORE.md inside) and removes it.
private struct DeleteInstanceSheet: View {
    let name: String
    let keys: ServerKeys
    let done: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var typed = ""
    @State private var running = false
    @State private var failure: String?
    @State private var unsaved: (token: String, documents: [UnsavedDocument])?

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            Text("Delete \(name)?").font(.title2.bold())
            Text("Whatever \(name) is running is stopped, then the instance is archived on the server "
                 + "(.supervisor/deleted/, with RESTORE.md inside) and removed: its chats, memory, documents, plugins "
                 + "and access. Accounts it signed in to on its own are not revoked.")
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            TextField("Type \(name) to confirm", text: $typed)
                .textFieldStyle(.roundedBorder)
                .disabled(running)
                .onSubmit {
                    if unsaved == nil { delete() }
                }
            if running {
                HStack(spacing: Design.Space.s8) {
                    ProgressView().controlSize(.small)
                    Text("Stopping and archiving: this can take a few minutes.").foregroundStyle(Color.textSecondary)
                }
            }
            if let failure {
                Text(failure).foregroundStyle(Color.danger).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let unsaved {
                Text("These documents are not in the archive, or not up to date there. They will be lost:",
                     tableName: "DocumentArchive")
                    .fixedSize(horizontal: false, vertical: true)
                ScrollView {
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        ForEach(unsaved.documents.indices, id: \.self) { index in
                            let document = unsaved.documents[index]
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(verbatim: document.path).font(.headline)
                                Text(verbatim: document.why).foregroundStyle(Color.textSecondary)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                }
                .frame(maxHeight: 180)
            }
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(running)
                Button(role: .destructive, action: delete) {
                    if unsaved != nil { Text("Delete All the Same", tableName: "DocumentArchive") } else { Text("Delete") }
                }
                .keyboardShortcut(unsaved == nil ? .defaultAction : nil)
                .disabled(typed != name || running)
            }
        }
        .padding(Design.Space.s24)
        .frame(width: 460)
        .interactiveDismissDisabled(running)
    }

    private func delete() {
        guard typed == name, !running else { return }
        running = true
        failure = nil
        Task {
            do {
                let answer = try await keys.localClient().deleteInstance(name, unsaved: unsaved?.token)
                done(answer.archive.map { String(localized: "Deleted \(answer.deleted). Archive: \($0)") }
                     ?? String(localized: "Deleted \(answer.deleted)."))
                dismiss()
            } catch {
                let api = APIError.from(error)
                if case .server(409, let refusal)? = api, refusal.code == "unsaved_documents",
                   let token = refusal.token, let documents = refusal.documents {
                    unsaved = (token, documents)
                } else {
                    unsaved = nil
                    // A server from before the route says "Nothing at …" (404 not_found, as for an unknown instance,
                    // which says "No instance named …").
                    failure = api?.status == 404 && api?.message.hasPrefix("No instance named") != true
                        ? String(localized: "This needs a newer SHAFT server: update it from Settings → Server.")
                        : api?.message ?? error.localizedDescription
                }
            }
            running = false
        }
    }
}
#endif

/// The server this device is paired with, and its services (restart, and on the Mac Update server and iPhone access).
private struct ServerPane: View {
    let session: SHAFTSession
    @State private var confirmingRestart: String?

    /// No services in the iOS demo: its sample server has none to restart.
    private var services: ServicesStore? {
        guard session.isPaired else { return nil }
        #if os(iOS)
        guard !session.isDemo else { return nil }
        #endif
        return session.store?.services
    }

    var body: some View {
        Group {
            if let credential = session.credential {
                Section("Server") {
                    if session.isDemo {
                        Text("Demo (sample data)")
                    } else {
                        LabeledContent("Address", value: credential.baseURL.absoluteString)
                        LabeledContent("Tailnet login", value: credential.login)
                        if let version = session.store?.services.serverVersion {
                            LabeledContent("Version", value: version)
                        }
                    }
                }
                .listRowBackground(Color.elevated)
            }
            if let store = session.store, store.claudeSignIn.showsPanel {
                ClaudeSignInView(signIn: store.claudeSignIn)
                    .id(ObjectIdentifier(store))
                    .listRowBackground(Color.elevated)
            }
            if let services, let restarter = session.store?.serverRestarter {
                ServerSection(store: services, restarter: restarter, confirming: $confirmingRestart)
            }
        }
        .settingsForm()
        .modifier(ClaudePlanRefresh(signIn: session.store?.claudeSignIn))
        .modifier(ServiceSettingsControls(store: services, confirming: $confirmingRestart))
    }
}

/// This device's pairing: its name, and Unpair or Forget (Leave the demo in the demo).
private struct DevicePane: View {
    let session: SHAFTSession
    @Environment(\.dismiss) private var dismiss
    @State private var unpairing = false
    @State private var forgetting = false

    var body: some View {
        Group {
            if let credential = session.credential, !session.isDemo {
                Section("This device") {
                    LabeledContent("Name", value: credential.name)
                    LabeledContent("Device", value: credential.device)
                }
                .listRowBackground(Color.elevated)
            }
            if let problem = session.problem {
                Section { Text(problem).foregroundStyle(Color.danger) }
                    .listRowBackground(Color.elevated)
            }
            if session.isDemo {
                Section {
                    Text("Demo (sample data)")
                    Button("Leave the demo") { session.leaveDemo(); dismiss() }
                        .foregroundStyle(Color.brand)
                        .buttonStyle(.plain)
                } footer: {
                    Text("Leaving removes the demo's drafts and returns to pairing.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            } else {
                Section {
                    Button("Unpair this device", role: .destructive) { unpairing = true }
                        .foregroundStyle(Color.danger)
                        .rowTextButton()
                    Button("Forget the pairing here only") { forgetting = true }
                        .foregroundStyle(Color.brand)
                        .rowTextButton()
                } footer: {
                    Text("Unpair tells the server; Forget is for when it cannot be reached (then run `shaft web unpair` on the Mac).")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
        }
        .settingsForm()
        .confirmationDialog("Unpair this device?", isPresented: $unpairing, titleVisibility: .visible) {
            Button("Unpair", role: .destructive) { Task { await session.unpair() } }
        } message: {
            #if os(iOS)
            Text("Message drafts stay here. Kept PDF marks are deleted. Pairing again needs a new link from `shaft web pair`.",
                 tableName: "PDFMarks")
            #else
            Text("Its drafts stay here. Pairing again needs a new link from `shaft web pair`.")
            #endif
        }
        .confirmationDialog("Forget the pairing on this device?", isPresented: $forgetting, titleVisibility: .visible) {
            Button("Forget", role: .destructive) { session.forget() }
        } message: {
            #if os(iOS)
            Text("Kept PDF marks are deleted.", tableName: "PDFMarks")
            #endif
        }
    }
}

import SHAFTKit
import SwiftUI

/// The app's Settings, one pane per job: a sidebar of panes beside the pane open on the Mac (the Settings window, ⌘,)
/// and on a wide iPad; on an iPhone, and in the iPad's sheet, the same list pushes each pane, as the system's Settings
/// app does. Before pairing it holds General and Appearance only.
enum SettingsPane: String, CaseIterable, Identifiable {
    case general, appearance, notifications, meetings, instances, server, serverKeys, device
    #if os(iOS)
    case location
    #endif

    var id: String { rawValue }

    /// The pane open in the Mac's Settings window, kept for the next time it opens.
    static let storageKey = "settings.pane"

    var title: LocalizedStringKey {
        switch self {
        case .general: "General"
        case .appearance: "Appearance"
        case .notifications: "Notifications"
        case .meetings: "Meetings"
        case .instances: "Instances"
        case .server: "Server"
        case .serverKeys: "Server keys"
        case .device: "This device"
        #if os(iOS)
        case .location: "Location"
        #endif
        }
    }

    /// The pane's title as a plain string: the window's title and what search matches.
    var name: String {
        switch self {
        case .general: String(localized: "General")
        case .appearance: String(localized: "Appearance")
        case .notifications: String(localized: "Notifications")
        case .meetings: String(localized: "Meetings")
        case .instances: String(localized: "Instances")
        case .server: String(localized: "Server")
        case .serverKeys: String(localized: "Server keys")
        case .device: String(localized: "This device")
        #if os(iOS)
        case .location: String(localized: "Location")
        #endif
        }
    }

    var symbol: String {
        switch self {
        case .general: "gearshape.fill"
        case .appearance: "textformat.size"
        case .notifications: "bell.badge.fill"
        case .meetings: "waveform"
        case .instances: "pause.circle.fill"
        case .server: "server.rack"
        case .serverKeys: "key.fill"
        case .device: "laptopcomputer.and.iphone"
        #if os(iOS)
        case .location: "location.fill"
        #endif
        }
    }

    /// The tile behind the pane's symbol, as the system's Settings colours its panes.
    var tint: Color {
        switch self {
        case .general: .gray
        case .appearance: .blue
        case .notifications: .red
        case .meetings: .purple
        case .instances: .orange
        case .server: .green
        case .serverKeys: .yellow
        case .device: .indigo
        #if os(iOS)
        case .location: .blue
        #endif
        }
    }

    /// What search finds the pane by, besides its title: the names of what it holds.
    var keywords: [String] {
        switch self {
        case .general: ["version", "updates", "update", "privacy", "policy", "about", "sparkle"]
        case .appearance: ["theme", "dark", "light", "text", "size", "font", "typeface", "serif", "rounded", "width",
                           "column", "spacing", "compact", "roomy"]
        case .notifications: ["push", "alerts", "permission", "apns"]
        case .meetings: ["record", "recording", "calendar", "call", "zoom", "teams", "meet", "suggest", "popup"]
        case .instances: ["paused", "resume", "hidden"]
        case .server: ["services", "restart", "api", "scheduler", "deploy", "update server", "address", "tailnet",
                       "iphone", "ipad", "phone", "tailscale", "demo"]
        case .serverKeys: ["keys", "token", "env", "api key", "secret"]
        case .device: ["pairing", "unpair", "forget", "name", "demo", "leave"]
        #if os(iOS)
        case .location: ["share", "permission", "places", "gps"]
        #endif
        }
    }

    func matches(_ query: String) -> Bool {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return true }
        return ([name] + keywords).contains { $0.localizedStandardContains(query) }
    }
}

struct SettingsView: View {
    /// Nil before the Mac is paired: General and Appearance only.
    let session: SHAFTSession?
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    #if os(macOS)
    @AppStorage(SettingsPane.storageKey) private var rawPane = SettingsPane.general.rawValue
    @Environment(\.serverKeys) private var serverKeys
    #else
    @State private var pane: SettingsPane?
    #endif

    /// The panes this session has, in order.
    private var panes: [SettingsPane] {
        guard let session, session.isPaired else { return [.general, .appearance] }
        return SettingsPane.allCases.filter { pane in
            switch pane {
            case .instances: !session.isDemo
            case .meetings:
                #if os(macOS)
                true
                #else
                false
                #endif
            #if os(iOS)
            case .location: !session.isDemo
            #endif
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
                    // Only a wide iPad shows the detail column with nothing chosen.
                    MarkMessage("Settings", message: Text("Choose a section."))
                }
            }
        }
        .navigationSplitViewStyle(.balanced)
        #if os(macOS)
        .frame(minWidth: 680, idealWidth: 760, maxWidth: .infinity, minHeight: 460, idealHeight: 560,
               maxHeight: .infinity)
        // Server keys over a tailnet pairing: shown once this Mac is found to run that server (ServerKeys.resolve).
        .task(id: serverKeys.map(ObjectIdentifier.init)) { await serverKeys?.resolve() }
        #endif
        .onDisappear {
            if let services = session?.store?.services, services.restarting.contains("scheduler"),
               !services.restarting.contains("api") { services.stop() }
        }
    }

    private var sidebar: some View {
        let shown = panes.filter { $0.matches(query) }
        return List(selection: selection) {
            ForEach(shown) { pane in
                NavigationLink(value: pane) { SettingsPaneLabel(pane: pane) }
            }
            if shown.isEmpty {
                Text("No results for “\(query)”").foregroundStyle(Color.textSecondary)
            }
        }
        .searchable(text: $query, placement: .sidebar, prompt: "Search")
        #if os(macOS)
        // Settings keeps its sidebar: nothing to hide it with.
        .toolbar(removing: .sidebarToggle)
        .navigationSplitViewColumnWidth(min: 190, ideal: 215, max: 260)
        .onSubmit(of: .search) { if let first = shown.first { selection.wrappedValue = first } }
        #else
        .scrollContentBackground(.hidden)
        .background(Color.canvas.ignoresSafeArea())
        .navigationTitle("Settings")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
        }
        #endif
    }

    @ViewBuilder
    private func detail(_ pane: SettingsPane) -> some View {
        Group {
            switch pane {
            case .general: GeneralPane(session: session)
            case .appearance: AppearancePane()
            case .notifications: if let session { NotificationsPane(session: session) }
            case .meetings:
                #if os(macOS)
                MeetingsSettingsPane()
                #else
                EmptyView()
                #endif
            case .instances: if let session { InstancesPane(session: session) }
            case .server: if let session { ServerPane(session: session) }
            case .serverKeys:
                #if os(macOS)
                if let serverKeys { ServerKeysSection(keys: serverKeys).settingsForm().id(ObjectIdentifier(serverKeys)) }
                #else
                EmptyView()
                #endif
            case .device: if let session { DevicePane(session: session) }
            #if os(iOS)
            case .location: if session?.isPaired == true, session?.isDemo == false { LocationSettingsPane() }
            #endif
            }
        }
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
            #if os(macOS)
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

/// Push: what the server says of it, and the system's permission.
private struct NotificationsPane: View {
    let session: SHAFTSession
    @Environment(AppModel.self) private var model
    @State private var push: PushStatus?
    @State private var pushProblem: String?

    var body: some View {
        Group {
            Section {
                if let push {
                    LabeledContent("Push", value: push.on ? "on (\(push.env ?? "?"))" : "off")
                }
                let notes = PushStatus.notes(push, loadProblem: pushProblem, registered: session.pushStatus)
                ForEach(notes, id: \.self) { note in
                    Text(note).font(.footnote).foregroundStyle(Color.textSecondary)
                }
                if push == nil && notes.isEmpty && !session.isDemo { ProgressView() }
                if let problem = push?.problem { Text(problem).font(.footnote).foregroundStyle(Color.warning) }
                if let error = model.pushError { Text(error).font(.footnote).foregroundStyle(Color.warning) }
                NotificationPermissionRow(model: model)
            } footer: {
                Text("Each instance chooses which of its messages notify you; this device only has to allow them.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
        }
        .settingsForm()
        .task {
            guard session.isPaired, !session.isDemo else { return }
            do {
                push = try await session.store?.client.pushStatus()
            } catch {
                if let error = APIError.from(error) { pushProblem = error.message }
            }
        }
    }
}

/// Paused instances, hidden from the sidebar, with Resume.
private struct InstancesPane: View {
    let session: SHAFTSession

    var body: some View {
        Section {
            if let store = session.store {
                if store.paused.isEmpty {
                    Text("No instance is paused.").foregroundStyle(Color.textSecondary)
                }
                ForEach(store.paused, id: \.name) { instance in
                    HStack {
                        Text(instance.name)
                        Spacer()
                        Button("Resume") { Task { await store.resume(instance.name) } }
                            .foregroundStyle(Color.brand)
                            .rowTextButton()
                    }
                }
                if let error = store.error {
                    Text(error.message).font(.footnote).foregroundStyle(Color.danger)
                }
            }
        } header: {
            Text("Paused")
        } footer: {
            Text("Paused instances are hidden from the sidebar. They still answer if you open their chat.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
        .settingsForm()
    }
}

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
            if let services {
                ServerSection(store: services, confirming: $confirmingRestart)
            }
        }
        .settingsForm()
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
            Text("Its drafts stay here. Pairing again needs a new link from `shaft web pair`.")
        }
        .confirmationDialog("Forget the pairing on this device?", isPresented: $forgetting, titleVisibility: .visible) {
            Button("Forget", role: .destructive) { session.forget() }
        }
    }
}

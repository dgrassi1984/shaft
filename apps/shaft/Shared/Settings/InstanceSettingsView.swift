#if os(macOS)
import AppKit
#endif
import SHAFTKit
import SwiftUI

/// An instance's settings, one pane per job, as the app's Settings: a sidebar of panes beside the pane open in a wide
/// sheet on the Mac and an iPad; on an iPhone the same list pushes each pane.
enum InstanceSettingsPane: String, CaseIterable, Identifiable {
    case general, model, usage, orders, urgentAlerts, voice, access, keys, watches, server

    var id: String { rawValue }

    var uxName: UXWord {
        switch self {
        case .general: "settings.instance.general"
        case .model: "settings.instance.model"
        case .usage: "settings.instance.usage"
        case .orders: "settings.instance.orders"
        case .voice: "settings.instance.voice"
        case .access: "settings.instance.access"
        case .keys: "settings.instance.keys"
        case .watches: "settings.instance.watches"
        case .server: "settings.instance.server"
        case .urgentAlerts: "settings.instance.urgent.alerts"
        }
    }

    /// The pane open the next time an instance's settings open on the Mac.
    static let storageKey = "instanceSettings.pane"

    var title: LocalizedStringKey {
        switch self {
        case .general: "General"
        case .model: "Model"
        case .usage: "Usage"
        case .orders: "Standing orders"
        case .urgentAlerts: "Urgent alerts"
        case .voice: "Voice"
        case .access: "Access"
        case .keys: "Keys"
        case .watches: "Watches"
        case .server: "Server"
        }
    }

    var name: String {
        switch self {
        case .general: String(localized: "General")
        case .model: String(localized: "Model")
        case .usage: String(localized: "Usage")
        case .orders: String(localized: "Standing orders")
        case .urgentAlerts: String(localized: "Urgent alerts")
        case .voice: String(localized: "Voice")
        case .access: String(localized: "Access")
        case .keys: String(localized: "Keys")
        case .watches: String(localized: "Watches")
        case .server: String(localized: "Server")
        }
    }

    var symbol: String {
        switch self {
        case .general: "gearshape.fill"
        case .model: "cpu.fill"
        case .usage: "chart.bar.xaxis"
        case .orders: "list.bullet.clipboard.fill"
        case .urgentAlerts: "bell.badge.fill"
        case .voice: "waveform"
        case .access: "lock.shield.fill"
        case .keys: "key.fill"
        case .watches: "eye.fill"
        case .server: "server.rack"
        }
    }

    var tint: Color {
        switch self {
        case .general: .gray
        case .model: .purple
        case .usage: .teal
        case .orders: .indigo
        case .urgentAlerts: .red
        case .voice: .pink
        case .access: .blue
        case .keys: .yellow
        case .watches: .orange
        case .server: .green
        }
    }
}

extension EnvironmentValues {
    @Entry var instanceAccessOnly = false
}

struct InstanceSettingsView: View {
    let store: InstanceSettingsStore
    let services: ServicesStore
    @Environment(InstancesStore.self) private var instances
    @Environment(\.dismiss) private var dismiss
    @Environment(\.instanceAccessOnly) private var accessOnly
    @Environment(\.scenePhase) private var scenePhase
    @State private var usualRoads: [UsualRoads.Entry] = []
    @State private var usualRoadsRead = ReadState()
    @State private var roadRevision = 0
    @State private var forgettingRoad = false
    @State private var roadError: String?
    @State private var confirmingPause = false
    @State private var pausing = false
    @State private var access: AccessResponse?
    @State private var telegramStatus: TelegramStatus?
    @State private var accessError: String?
    /// Moves with every grant written: an access read begun before one must not put the older answer over it.
    @State private var accessRevision = 0
    @State private var accessChangeError: String?
    @State private var confirmingRestart: String?
    /// The sheet's, not a pane's: a change still running when its pane is left keeps the others locked out, and the
    /// Voice pane's last results are there when it comes back.
    @State private var accessSaving = false
    @State private var voice = VoiceSettingsModel()
    @State private var keysStore: InstanceKeysStore?
    @State private var sshStore: InstanceSSHStore?
    @State private var sshSheet: InstanceSSHSheetTarget?
    @State private var keySheet: InstanceKeySheetTarget?
    @State private var confirmingDeleteKey: InstanceKey?
    @State private var ordersStore: InstanceOrdersStore?
    @State private var confirmingDropOrder: StandingOrder?
    @State private var urgentAlertsStore: InstanceUrgentAlertsStore?
    @State private var confirmingCancelAlert: UrgentAlert?
    @State private var pane: InstanceSettingsPane?
    @State private var compactColumn: NavigationSplitViewColumn
    #if os(macOS)
    @AppStorage(InstanceSettingsPane.storageKey) private var rawPane = InstanceSettingsPane.general.rawValue
    #else
    @Environment(\.horizontalSizeClass) private var sizeClass
    #endif

    init(store: InstanceSettingsStore, services: ServicesStore, initialPane: InstanceSettingsPane? = nil) {
        self.store = store
        self.services = services
        _pane = State(initialValue: initialPane)
        _compactColumn = State(initialValue: initialPane == nil ? .sidebar : .detail)
    }

    var body: some View {
        Group {
            if store.unsupported {
                stack {
                    VStack(spacing: Design.Space.s8) {
                        Text("This needs a newer SHAFT server.")
                        Text("Update the server to change settings here.").foregroundStyle(Color.textSecondary)
                    }
                }
            } else if let error = store.loadError, store.settings == nil {
                stack {
                    VStack(spacing: Design.Space.s8) {
                        Text(error.message).foregroundStyle(Color.warning)
                        Button("Try again") { Task { await store.load() } }.foregroundStyle(Color.brand)
                    }
                }
            } else if let settings = store.settings {
                if accessOnly {
                    stack { detail(.access, settings) }
                } else {
                    panes(settings)
                }
            } else {
                stack { ProgressView("Loading settings…") }
            }
        }
        #if os(macOS)
        .frame(minWidth: 680, idealWidth: 780, maxWidth: .infinity, minHeight: 480, idealHeight: 600,
               maxHeight: .infinity)
        #endif
        .interactiveDismissDisabled(ordersBusy)
        .task { await store.load() }
        .task { await loadAccess() }
        .task(id: store.instance) { await loadTelegram() }
        .task { await loadKeys() }
        .task(id: store.instance) {
            if let currentSSHStore {
                await currentSSHStore.load()
            } else {
                sshSheet = nil
                let ssh = InstanceSSHStore(client: instances.client, instance: store.instance)
                sshStore = ssh
                await ssh.load()
            }
        }
        .sheet(item: $sshSheet) { target in
            if target.store === currentSSHStore { target.sheet() }
        }
        .modifier(ServiceSettingsControls(store: services, confirming: $confirmingRestart))
        .modifier(InstanceKeysControls(store: keysStore, sheet: $keySheet, confirmingDelete: $confirmingDeleteKey))
        .modifier(InstanceOrdersControls(store: ordersStore, confirmingDrop: $confirmingDropOrder))
        .modifier(InstanceUrgentAlertsControls(store: urgentAlertsStore, confirmingCancel: $confirmingCancelAlert))
        .onDisappear {
            // stop() cancels every watcher, including the API's bounded confirmation watch.
            if services.restarting.contains("scheduler"), !services.restarting.contains("api") { services.stop() }
        }
        .confirmationDialog("Pause \(store.instance)?", isPresented: $confirmingPause, titleVisibility: .visible) {
            Button("Pause") { setPaused(true) }
        } message: {
            Text("A running cycle is asked to stop at its next turn.")
        }
        .alert("Couldn't change access", isPresented: Binding(
            get: { accessChangeError != nil },
            set: { if !$0 { accessChangeError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(accessChangeError ?? "")
        }
    }

    private var currentSSHStore: InstanceSSHStore? {
        guard let sshStore, sshStore.matches(client: instances.client, instance: store.instance) else { return nil }
        return sshStore
    }

    private var ordersBusy: Bool {
        ordersStore?.busy == true || urgentAlertsStore?.busy == true
    }

    /// Before the settings load: the message alone, titled, with Done.
    private func stack<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        NavigationStack {
            content()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .navigationTitle(accessOnly ? "\(store.instance) · Access" : store.instance)
                #if os(iOS)
                .navigationBarTitleDisplayMode(.inline)
                #endif
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() }.disabled(ordersBusy) } }
                .background(Color.canvas.ignoresSafeArea())
        }
    }

    /// The panes this instance has: Watches only where the server offers one.
    private func shownPanes(_ settings: InstanceSettings) -> [InstanceSettingsPane] {
        InstanceSettingsPane.allCases.filter { pane in
            pane != .watches || SettingField.watches.contains { settings.watch($0) != nil }
        }
    }

    private func selection(_ shown: [InstanceSettingsPane]) -> Binding<InstanceSettingsPane?> {
        #if os(macOS)
        Binding(get: {
            let stored = pane ?? InstanceSettingsPane(rawValue: rawPane) ?? .general
            return shown.contains(stored) ? stored : .general
        }, set: {
            guard let selected = $0 else { return }
            if pane == nil { rawPane = selected.rawValue }
            else { pane = selected }
        })
        #else
        // A pane that went away (Watches, when the server stops offering any) is no longer chosen.
        Binding(get: { pane.flatMap { shown.contains($0) ? $0 : nil } }, set: { pane = $0 })
        #endif
    }

    private func panes(_ settings: InstanceSettings) -> some View {
        let shown = shownPanes(settings)
        let selection = selection(shown)
        return NavigationSplitView(preferredCompactColumn: $compactColumn) {
            List(selection: selection.uxRows("settings.instance") { $1 != nil && $1 != $0 }) {
                // A sheet on the Mac has no title bar: the instance's name heads its panes.
                Section {
                    ForEach(shown) { pane in
                        NavigationLink(value: pane) {
                            SettingsTileLabel(title: pane.title, symbol: pane.symbol, tint: pane.tint)
                        }
                    }
                } header: {
                    #if os(macOS)
                    Text(store.instance)
                    #endif
                }
            }
            .uxScreen("settings.instance")
            .navigationTitle(store.instance)
            #if os(macOS)
            .toolbar(removing: .sidebarToggle)
            .navigationSplitViewColumnWidth(min: 180, ideal: 200, max: 240)
            #else
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if sizeClass == .compact {
                    ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() }.disabled(ordersBusy) }
                }
            }
            #endif
        } detail: {
            NavigationStack {
                if let pane = selection.wrappedValue {
                    detail(pane, settings)
                        .navigationTitle(pane.name)
                        #if os(iOS)
                        .navigationBarTitleDisplayMode(.inline)
                        #endif
                        .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() }.disabled(ordersBusy) } }
                } else {
                    MarkMessage("\(store.instance)", message: Text("Choose a section."))
                        #if os(iOS)
                        .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() }.disabled(ordersBusy) } }
                        #endif
                }
            }
        }
        .navigationSplitViewStyle(.balanced)
        #if os(iOS)
        .onChange(of: sizeClass, initial: true) {
            if sizeClass == .regular, selection.wrappedValue == nil { pane = shown.first }
        }
        #endif
    }

    @ViewBuilder
    private func detail(_ pane: InstanceSettingsPane, _ settings: InstanceSettings) -> some View {
        Form {
            // Only when there is a message: an always-present empty Section here made macOS draw the next
            // section's header as a row inside its box instead of above it like the others.
            if let message = store.saveError ?? store.notice {
                Section {} footer: {
                    Text(message).foregroundStyle(store.saveError == nil ? Color.textSecondary : Color.warning)
                }
            }
            // On the panes these settings fill; the others say so of their own reads. A row, not a bar above the panes:
            // there the title bar covers the first rows.
            if let error = store.loadError, [.general, .model, .voice, .watches].contains(pane) {
                Section { LoadWarnings(error.message) { await store.load() } }
                    .listRowBackground(Color.elevated)
            }
            switch pane {
            case .general: general(settings)
            case .model: model(settings)
            case .usage: UsagePane(store: store)
            case .orders:
                if let ordersStore {
                    InstanceOrdersSection(store: ordersStore, confirmingDrop: $confirmingDropOrder)
                } else {
                    Section("In force") { ProgressView("Loading standing orders…") }
                        .listRowBackground(Color.elevated)
                }
            case .urgentAlerts:
                if let urgentAlertsStore {
                    InstanceUrgentAlertsSection(store: urgentAlertsStore, confirmingCancel: $confirmingCancelAlert)
                } else {
                    Section("In force") { ProgressView("Loading urgent alerts…") }
                        .listRowBackground(Color.elevated)
                }
            case .voice: VoiceSettingsSection(store: store, client: instances.client, settings: settings, model: voice)
            case .access:
                InstanceAccessSection(client: instances.client, instance: store.instance,
                                      sshStore: currentSSHStore, sshSheet: $sshSheet,
                                      access: $access, revision: $accessRevision, error: $accessError, saving: $accessSaving,
                                      changeError: $accessChangeError, telegramStatus: telegramStatus,
                                      load: reloadAccess)
            case .keys:
                if let keysStore {
                    InstanceKeysSection(store: keysStore, sheet: $keySheet, confirmingDelete: $confirmingDeleteKey)
                } else {
                    Section("Keys") { ProgressView("Loading keys…") }
                        .listRowBackground(Color.elevated)
                }
            case .watches: watches(settings)
            case .server:
                ServerSection(store: services, restarter: instances.serverRestarter, confirming: $confirmingRestart)
            }
        }
        .uxScreen(pane.uxName)
        .formStyle(.grouped)
        .disabled(store.saving != nil || pausing)
        .scrollContentBackground(.hidden)
        .background(Color.canvas.ignoresSafeArea())
        .task(id: pane) {
            if pane == .orders { await loadOrders() }
            if pane == .urgentAlerts { await loadUrgentAlerts() }
            if pane == .general { await loadUsualRoads() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active, pane == .orders {
                Task { await loadOrders() }
            }
            if phase == .active, pane == .urgentAlerts {
                Task { await loadUrgentAlerts() }
            }
        }
        #if os(macOS)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            if pane == .orders {
                Task { await loadOrders() }
            }
            if pane == .urgentAlerts {
                Task { await loadUrgentAlerts() }
            }
        }
        #endif
    }

    private func loadUsualRoads() async {
        guard !forgettingRoad else { return }
        roadRevision += 1
        let revision = roadRevision
        do {
            let response = try await instances.client.usualRoads(store.instance)
            guard !Task.isCancelled, revision == roadRevision else { return }
            usualRoads = response.usual
            usualRoadsRead.succeed()
        } catch {
            guard !Task.isCancelled, revision == roadRevision, let error = APIError.from(error) else { return }
            if error.status == 404 { usualRoadsRead.reset() }
            else { usualRoadsRead.fail(error.message) }
        }
    }

    @ViewBuilder
    private func general(_ settings: InstanceSettings) -> some View {
        Section {
            HStack {
                Toggle("Paused", isOn: Binding(
                    get: { store.settings?.paused ?? false },
                    set: { if $0 { confirmingPause = true } else { setPaused(false) } }
                ))
                if pausing { ProgressView().controlSize(.small) }
            }
            SettingTextRow(store: store, field: .wakeInterval, label: "Wake interval (minutes)")
            if settings.wakeInterval.value == 0, settings.wakeOnMessages != nil {
                savingRow(.wakeOnMessages) {
                    Toggle(isOn: Binding(
                        get: { store.settings?.wakeOnMessages?.value ?? false },
                        set: { value in Task { await store.save(.wakeOnMessages, value: .bool(value)) } }
                    )) {
                        Text("Wake it when another instance writes", tableName: "MessageWake")
                    }
                }
            }
        } header: { Text("Autonomy") } footer: {
            Text("0 means no scheduled wakes.").foregroundStyle(Color.textSecondary)
            if settings.wakeInterval.value == 0, let wake = settings.wakeOnMessages {
                Text("Messages from other instances can wake it at most once every \(wake.minMinutes) minutes and \(wake.perDay) times a day.",
                     tableName: "MessageWake")
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .listRowBackground(Color.elevated)
        Section {
            savingRow(.channel) {
                Picker("Channel", selection: stringBinding(.channel, read: { store.settings?.channel.value ?? "auto" })) {
                    Text("Automatic").tag("auto")
                    Text("App").tag("web")
                    Text("Telegram").tag("telegram")
                }
            }
        } header: { Text("Notifications") } footer: {
            Text("While a conversation is open, messages arrive there anyway.").foregroundStyle(Color.textSecondary)
            if settings.channel.value == "telegram",
               (telegramStatus.map { !$0.ready } ?? (access?.telegram == false)) {
                Text("Telegram is not set up. Set it up in Access on the Mac that runs SHAFT.")
                    .foregroundStyle(Color.warning)
            }
        }
        .listRowBackground(Color.elevated)
        Section {
            SettingTextRow(store: store, field: .operatorName, label: "Your name")
            if settings.readingProgress != nil {
                savingRow(.readingProgress) {
                    Toggle("Tell \(store.instance) what you have opened", isOn: Binding(
                        get: { store.settings?.readingProgress?.value == "on" },
                        set: { on in Task { await store.save(.readingProgress, value: .string(on ? "on" : "off")) } }
                    ))
                }
            }
        } header: { Text("You") } footer: {
            if settings.readingProgress != nil {
                Text("Which answers reached a screen, which documents you opened, which proposals you answered. Never taken as read or approved.")
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .listRowBackground(Color.elevated)
        if !usualRoads.isEmpty || usualRoadsRead.failure != nil {
            Section("Usual roads") {
                if let failure = usualRoadsRead.failure {
                    LoadWarnings(failure) { await loadUsualRoads() }
                        .disabled(forgettingRoad)
                }
                ForEach(usualRoads) { road in
                    HStack {
                        Text(road.name).lineLimit(1)
                        Spacer(minLength: Design.Space.s8)
                        Button(role: .destructive) {
                            roadRevision += 1
                            forgettingRoad = true
                            roadError = nil
                            Task {
                                defer { forgettingRoad = false }
                                do {
                                    usualRoads = try await instances.client.forgetUsualRoad(store.instance, name: road.name).usual
                                    usualRoadsRead.succeed()
                                } catch {
                                    roadError = APIError.from(error)?.message
                                }
                            }
                        } label: {
                            Image(systemName: "trash").quietHitArea()
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Delete \(road.name)")
                        .disabled(forgettingRoad)
                    }
                }
                if let roadError {
                    Text(roadError).font(.footnote).foregroundStyle(Color.warning)
                }
            }
            .listRowBackground(Color.elevated)
        }
    }

    @ViewBuilder
    private func model(_ settings: InstanceSettings) -> some View {
        let current = settings.model
        let backends = current.backends ?? []
        let hasCurrentBackend = backends.contains { $0.id == current.backend }
        let choices = hasCurrentBackend ? current.choices.filter { $0.backend == current.backend } : current.choices
        let selection = stringBinding(.model, read: { store.settings?.model.value ?? "" })
        Section {
            if !backends.isEmpty {
                savingRow(.model) {
                    Picker("Backend", selection: Binding<String?>(
                        get: { store.settings?.model.backend },
                        set: { backend in
                            guard let backend, backend != current.backend,
                                  let choice = current.choices.first(where: { $0.backend == backend }) else { return }
                            selection.wrappedValue = choice.model
                        }
                    )) {
                        if !hasCurrentBackend {
                            Text(current.backend ?? String(localized: "Not set")).tag(current.backend)
                        }
                        ForEach(backends, id: \.id) { backend in
                            Text(backend.label).tag(Optional(backend.id))
                        }
                    }
                }
            }
            savingRow(.model) {
                Picker("Model", selection: selection) {
                    if !backends.isEmpty, !choices.contains(where: { $0.model == current.value }) {
                        Text(current.value).tag(current.value)
                    }
                    ForEach(choices, id: \.model) { choice in
                        Text(hasCurrentBackend ? choice.name ?? choice.label : choice.label).tag(choice.model)
                    }
                }
            }
            if let choices = settings.effort.choices {
                savingRow(.effort) {
                    Picker("Effort", selection: Binding<String?>(
                        get: { store.settings?.effort.value },
                        set: { value in Task { await store.save(.effort, value: value.map(SettingValue.string) ?? .null) } }
                    )) {
                        if let value = settings.effort.value, !choices.contains(value) {
                            Text(value).tag(Optional(value))
                        }
                        if settings.effort.value == nil { Text("Not set").tag(String?.none) }
                        ForEach(choices, id: \.self) { Text($0).tag(Optional($0)) }
                    }
                }
            } else {
                // Unknown levels (the model's listing could not be read): show the value, never hide the row
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    LabeledContent("Effort", value: settings.effort.value ?? "Not set")
                    Text("Effort choices are unavailable.").font(.footnote).foregroundStyle(Color.textSecondary)
                }
            }
        } header: {
            Text("Model")
        } footer: {
            Text("A plan backend runs on your own subscription through its CLI; a per-call backend bills each call.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
        Section {
            SettingTextRow(store: store, field: .cloudCap, label: "Daily cloud cap ($)")
            LabeledContent("Spent today", value: String(format: "$%.2f", settings.cloudCap.spentToday))
        } header: { Text("Limits") } footer: {
            Text("Empty removes this instance's override. The default cap still applies.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    @ViewBuilder
    private func watches(_ settings: InstanceSettings) -> some View {
        Section {
            ForEach(SettingField.watches, id: \.self) { field in
                if let watch = settings.watch(field) {
                    savingRow(field) {
                        Picker(Self.watchLabel(field), selection: stringBinding(field, read: {
                            store.settings?.watch(field)?.value ?? "off"
                        })) {
                            if !watch.choices.contains(watch.value) { Text(watch.value).tag(watch.value) }
                            ForEach(watch.choices, id: \.self) { Text(Self.watchChoice($0)).tag($0) }
                        }
                    }
                }
            }
        } footer: {
            Text("What \(store.instance) hears about by itself on what you granted it: nothing, a note in its "
                 + "inbox, or a note that also wakes it. A meeting is sent once, when its transcript is first ready.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func loadAccess() async {
        let revision = accessRevision
        do {
            let answer = try await instances.client.access(store.instance)
            guard !Task.isCancelled, revision == accessRevision else { return }
            access = answer
            accessError = nil
        } catch {
            if !Task.isCancelled, revision == accessRevision, let failure = APIError.from(error) {
                accessError = failure.message
            }
        }
    }

    private func loadTelegram() async {
        telegramStatus = try? await instances.client.telegramStatus(store.instance)
    }

    private func reloadAccess() async {
        await loadAccess()
        await loadTelegram()
    }

    private func loadKeys() async {
        let store = keysStore ?? InstanceKeysStore(client: instances.client, instance: store.instance)
        keysStore = store
        await store.load()
    }

    private func loadOrders() async {
        let store = ordersStore ?? InstanceOrdersStore(client: instances.client, instance: store.instance)
        ordersStore = store
        await store.load()
    }

    private func loadUrgentAlerts() async {
        let store = urgentAlertsStore ?? InstanceUrgentAlertsStore(client: instances.client, instance: store.instance)
        urgentAlertsStore = store
        await store.load()
    }

    private func stringBinding(_ field: SettingField, read: @escaping () -> String) -> Binding<String> {
        Binding(get: read, set: { value in Task { await store.save(field, value: .string(value)) } })
    }

    private func savingRow<Content: View>(_ field: SettingField, @ViewBuilder content: () -> Content) -> some View {
        HStack {
            content()
            if store.saving == field { ProgressView().controlSize(.small) }
        }
    }

    private func setPaused(_ value: Bool) {
        pausing = true
        Task {
            await store.setPaused(value)
            pausing = false
        }
    }

    static func watchLabel(_ field: SettingField) -> String {
        switch field {
        case .watchMeetings: "Meetings"
        case .watchMail: "Mail"
        case .watchCalendar: "Calendar"
        case .watchGchat: "Google Chat"
        case .watchMessenger: "Signal and WhatsApp"
        default: field.rawValue
        }
    }

    static func watchChoice(_ value: String) -> String {
        switch value {
        case "off": "Off"
        case "inbox": "Inbox note"
        case "wake": "Inbox note and wake"
        default: value
        }
    }
}

private struct InstanceAccessSection: View {
    let client: APIClient
    let instance: String
    let sshStore: InstanceSSHStore?
    @Binding var sshSheet: InstanceSSHSheetTarget?
    @Binding var access: AccessResponse?
    @Binding var revision: Int
    @Binding var error: String?
    @Binding var saving: Bool
    @Binding var changeError: String?
    let telegramStatus: TelegramStatus?
    let load: () async -> Void
    @Environment(InstancesStore.self) private var instances
    /// This device's location sharing: switching an instance's "Your location" on turns it on here, which asks for
    /// the system's location permission. Absent where the app gives none (the demo).
    @Environment(LocationSharing.self) private var locationSharing: LocationSharing?
    @State private var folderPath = ""
    @State private var pendingWritableFolder: AccessResponse.SharedFolder?
    @State private var folderChangeError: String?
    @State private var tailnetHost = ""
    @State private var openMessengers: Set<String> = []
    @State private var appleRemindersGrantVersion = 0
    @State private var confirmingAskFirstOff = false
    @State private var allowanceNow = Date()
    /// The server runs on this Mac (LocalServer): Add Folder… opens the picker; nil while that is being asked.
    @State private var serverIsThisMac: Bool?

    #if os(macOS)
    @Environment(\.googleRelogin) private var relogin
    @State private var localSetupClient: APIClient?
    @State private var locatingSetupClient = true
    @State private var addingGoogle = false
    @State private var settingUpTelegram = false
    #endif

    private static let addOnServer = "Add an account in the SHAFT app on the Mac that runs SHAFT."

    /// Accounts whose card is the other way from its default (open when it is the only account, folded otherwise),
    /// as "instance/alias" lines: the cards stay as the operator left them.
    @AppStorage("instanceSettings.access.toggledAccounts") private var toggledAccounts = ""

    var body: some View {
        if let access {
            if let askFirst = access.askFirst { confirmationsSection(askFirst) }
            if let allowances = access.allowances { allowancesSection(allowances) }
            accountsSection(access)
            ForEach(AccessChanges.accounts(current: access), id: \.alias) { account in
                accountCard(account, access: access)
            }
            #if os(macOS)
            addGoogleSection(access)
            telegramSection
            #endif
            personalSection(access)
            if let appleReminders = access.appleReminders { appleRemindersSection(appleReminders) }
            if let archive = access.archive {
                Section {
                    ArchiveAccessRows(archive: archive, instance: instance) { setGrant($0) }
                        .disabled(saving || error != nil)
                } header: {
                    Text("Document archive", tableName: "DocumentArchive")
                }
                .listRowBackground(Color.elevated)
            }
            if let tabs = access.browserTabs {
                Section {
                    BrowserTabAccessRows(tabs: tabs, client: client, showEmpty: error == nil, setGrant: setGrant,
                                         updateLinked: { self.access?.browserTabs?.linked = $0 })
                        .disabled(saving)
                } header: {
                    Text("Your browser")
                }
                .listRowBackground(Color.elevated)
            }
            #if os(macOS)
            if let screen = access.screen {
                Section {
                    ScreenAccessRows(instance: instance, screen: screen, showEmpty: error == nil, setGrant: setGrant)
                        .disabled(saving)
                } header: {
                    Text("Screen")
                }
                .listRowBackground(Color.elevated)
            }
            #endif
            if let folders = access.folders { foldersSection(folders) }
            if let messengers = access.messengers {
                ForEach(messengers) { messenger in
                    messengerCard(messenger, first: messenger.id == messengers.first?.id)
                }
            }
            if let printers = access.printers { printersSection(printers, problem: access.printersProblem) }
            if let available = access.shortcutsAvailable { shortcutsSection(access, available: available) }
            if let tailnet = access.tailnet { tailnetSection(tailnet) }
            if let sshStore { InstanceSSHSection(store: sshStore, sheet: $sshSheet) }
        } else {
            Section {
                LoadWarnings(error) { await load() }
                if error == nil { LoadPending("Loading access…") }
            }
            .listRowBackground(Color.elevated)
        }
    }

    /// Heads the account cards: the one place a change in flight or a reload's failure shows, whatever card it is in.
    @ViewBuilder
    private func accountsSection(_ access: AccessResponse) -> some View {
        let empty = AccessChanges.accounts(current: access).isEmpty
        if empty || error != nil {
            Section {
                if empty && error == nil {
                    #if os(macOS)
                    Text("No Google accounts are signed in.").foregroundStyle(Color.textSecondary)
                    #else
                    Text(Self.addOnServer).foregroundStyle(Color.textSecondary)
                    #endif
                }
                LoadWarnings(error) { await load() }
            } header: {
                accountsHeader
            }
            .listRowBackground(Color.elevated)
        }
    }

    #if os(macOS)
    // The tasks and sheets hang on one row, never on the Section, which would repeat them for every row.
    private func addGoogleSection(_ access: AccessResponse) -> some View {
        Section {
            HStack {
                if localSetupClient != nil {
                    Button("Add Google Account…") { addingGoogle = true }
                } else if locatingSetupClient {
                    ProgressView().controlSize(.small)
                } else {
                    Text(Self.addOnServer).foregroundStyle(Color.textSecondary)
                }
            }
            .task(id: client.credential) {
                localSetupClient = nil
                locatingSetupClient = true
                let local = await relogin?.localClient()
                guard !Task.isCancelled else { return }
                localSetupClient = local
                locatingSetupClient = false
            }
            .sheet(isPresented: $addingGoogle, onDismiss: { Task { await load() } }) {
                if let localSetupClient, let relogin {
                    let aliases = Set(AccessChanges.accounts(current: access).map(\.alias))
                    AddGoogleAccountSheet(local: localSetupClient, relogin: relogin,
                                          model: AddGoogleAccountModel(aliases: aliases)) {
                        addingGoogle = false
                    }
                }
            }
        }
        .listRowBackground(Color.elevated)
    }

    private var telegramSection: some View {
        Section {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                if let telegramStatus {
                    Text(TelegramSetup.summary(telegramStatus)).foregroundStyle(Color.textSecondary)
                    if !telegramStatus.ready {
                        if localSetupClient != nil {
                            Button(telegramStatus.token ? "Finish Setup…" : "Set Up Telegram…") {
                                settingUpTelegram = true
                            }
                        } else if !locatingSetupClient {
                            Text("Set up Telegram in the SHAFT app on the Mac that runs SHAFT.")
                                .foregroundStyle(Color.textSecondary)
                        }
                    }
                } else {
                    Button("Check Telegram status") { Task { await load() } }
                }
            }
            .sheet(isPresented: $settingUpTelegram, onDismiss: { Task { await load() } }) {
                if let localSetupClient, let telegramStatus {
                    TelegramSetupSheet(local: localSetupClient, instance: instance,
                                       setup: TelegramSetup(status: telegramStatus))
                }
            }
        } header: {
            Text("Telegram")
        }
        .listRowBackground(Color.elevated)
    }
    #endif

    private var accountsHeader: some View {
        HStack(spacing: Design.Space.s8) {
            Text("Google accounts")
            if saving { ProgressView().controlSize(.small) }
        }
    }

    private func accountKey(_ alias: String) -> String { "\(instance)/\(alias)" }

    private func isOpen(_ alias: String) -> Bool {
        let byDefault = access.map { AccessChanges.accounts(current: $0).count == 1 } ?? false
        let toggled = toggledAccounts.split(separator: "\n").contains { $0 == accountKey(alias) }
        return byDefault != toggled
    }

    private func toggle(_ alias: String) {
        let key = accountKey(alias)
        var lines = toggledAccounts.split(separator: "\n").map(String.init)
        if let at = lines.firstIndex(of: key) { lines.remove(at: at) } else { lines.append(key) }
        toggledAccounts = lines.joined(separator: "\n")
    }

    /// One card per Google account: who it is and what it grants, then (open) its rows.
    private func accountCard(_ account: AccessResponse.GoogleAccount, access: AccessResponse) -> some View {
        let open = isOpen(account.alias)
        let first = AccessChanges.accounts(current: access).first?.alias == account.alias
        return Section {
            Button {
                withAnimation(.snappy(duration: 0.2)) { toggle(account.alias) }
            } label: {
                GoogleAccountHeader(account: account, parts: AccessChanges.summary(alias: account.alias, current: access),
                                    open: open)
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Folds this account's access" : "Shows this account's access")
            if open {
                GoogleAccountAccess(client: client, instance: instance, account: account, access: access,
                                    refresh: load, addDocument: { setGrant($0, onSuccess: $1) }) {
                    setGrants($0)
                }
                .disabled(saving)
            }
        } header: {
            if first, error == nil { accountsHeader }
        }
        .listRowBackground(Color.elevated)
    }

    private func messengerCard(_ messenger: AccessResponse.Messenger, first: Bool) -> some View {
        let open = openMessengers.contains(messenger.id)
        return Section {
            Button {
                withAnimation(.snappy(duration: 0.2)) {
                    if open { openMessengers.remove(messenger.id) } else { openMessengers.insert(messenger.id) }
                }
            } label: {
                HStack(spacing: Design.Space.s8) {
                    Image(systemName: "bubble.left.and.bubble.right")
                        .foregroundStyle(Color.brand)
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(messenger.name).foregroundStyle(Color.textPrimary)
                        Text(messengerSummary(messenger)).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    Spacer()
                    Image(systemName: open ? "chevron.down" : "chevron.right")
                        .foregroundStyle(Color.textSecondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Folds this app's access" : "Shows this app's access")
            if open {
                MessengerAccountAccess(messenger: messenger, client: client, setGrants: { setGrants($0) },
                                       refresh: { try await refreshMessenger(messenger.id) })
                    .disabled(saving)
            }
        } header: {
            if first { Text("Signal and WhatsApp") }
        }
        .listRowBackground(Color.elevated)
    }

    private func messengerSummary(_ messenger: AccessResponse.Messenger) -> LocalizedStringKey {
        if messenger.all { return "Every conversation" }
        if messenger.chats.isEmpty { return "Nothing granted" }
        if messenger.chats.count == 1 { return "1 conversation" }
        return "\(messenger.chats.count) conversations"
    }

    private func refreshMessenger(_ app: String) async throws -> Bool {
        let answer = try await client.access(instance)
        try Task.checkCancellation()
        guard let fresh = answer.messengers?.first(where: { $0.id == app }),
              let index = access?.messengers?.firstIndex(where: { $0.id == app }) else { return false }
        // A permission check can finish during a grant. Update only the reader status.
        access?.messengers?[index].state = fresh.state
        access?.messengers?[index].problem = fresh.problem
        return fresh.state == "ready"
    }

    private func refreshAppleReminders() async throws -> String? {
        let grantVersion = appleRemindersGrantVersion
        let answer = try await client.access(instance)
        try Task.checkCancellation()
        guard let fresh = answer.appleReminders else { return nil }
        // A permission check can finish during or after a grant; preserve the current grants in either case.
        if saving, let current = access?.appleReminders {
            let grantedIDs = Set(current.lists.filter(\.granted).map(\.id))
            var merged = fresh
            merged.all = current.all
            merged.lists = fresh.lists.map { list in
                var list = list
                list.granted = grantedIDs.contains(list.id)
                return list
            }
            let freshIDs = Set(merged.lists.map(\.id))
            merged.lists += current.lists.filter { $0.granted && !freshIDs.contains($0.id) }
            access?.appleReminders = merged
        } else if grantVersion != appleRemindersGrantVersion {
            access?.appleReminders?.state = fresh.state
            access?.appleReminders?.problem = fresh.problem
        } else {
            access?.appleReminders = fresh
        }
        return fresh.state
    }

    private func confirmationsSection(_ askFirst: AccessResponse.AskFirst) -> some View {
        Section {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Toggle("Ask me before actions that are hard to undo", isOn: Binding(
                    get: { self.access?.askFirst?.on == true },
                    set: { on in
                        guard on != (self.access?.askFirst?.on == true) else { return }
                        if on {
                            setGrant(AccessGrant(grant: "ask_first", action: "grant"))
                        } else {
                            confirmingAskFirstOff = true
                        }
                    }
                ))
                .disabled(saving)
                .accessibilityHint(askFirst.on ? Text("Turning this off requires confirmation.") : Text(""))
                .confirmationDialog("Stop asking you first?", isPresented: $confirmingAskFirstOff,
                                    titleVisibility: .visible) {
                    Button("Stop Asking", role: .destructive) {
                        setGrant(AccessGrant(grant: "ask_first", action: "revoke"))
                    }
                    Button("Cancel", role: .cancel) {}
                } message: {
                    let message = String(localized: "\(instance) will run the Shortcuts you allow and delete items from the Apple Reminders lists you allow without asking you, including in its own autonomous cycles. It will send Google Chat messages as you when you ask it to in a conversation. Deleted reminders cannot be recovered from SHAFT.")
                    let warning = String(localized: "This also lifts the block you set on actions that went too far.")
                    Text(verbatim: askFirst.overreach ? message + " " + warning : message)
                }
                AccessNote("Running one of your Shortcuts")
                AccessNote("Deleting items from your Apple Reminders lists")
                AccessNote("Sending a Google Chat message as you: you press Send on the draft")
                if askFirst.on, askFirst.overreach {
                    Text("Some actions are blocked because you marked one as going too far. Turning this off lifts the block.")
                        .font(.footnote).foregroundStyle(Color.warning)
                }
            }
        } header: {
            Text("Confirmations")
        } footer: {
            Text("On: the instance shows you a card. You can approve one run, and some cards can allow the same request for a while. SSH hosts follow their own setting: a host set to Run freely never asks. Calendar invitations to other people always wait for your approval.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    @ViewBuilder
    private func allowancesSection(_ allowances: AccessResponse.Allowances) -> some View {
        let now = max(allowanceNow, Date())
        let active = allowances.active.filter { $0.expires > now }
        if !active.isEmpty || !allowances.log.isEmpty {
            Section {
                ForEach(active) { allowance in
                    AllowanceRow(allowance: allowance, saving: saving) {
                        setGrants([AccessGrant(grant: "allowance", action: "revoke", what: allowance.id)],
                                  reloadOnFailure: true)
                    }
                    .task(id: allowance.expires) {
                        // It leaves the list when its time is over, also while the pane stays open.
                        do { try await Task.sleep(for: .seconds(max(0, allowance.expires.timeIntervalSinceNow))) }
                        catch { return }
                        allowanceNow = Date()
                    }
                }
                if !allowances.log.isEmpty {
                    DisclosureGroup("History") {
                        ForEach(allowances.log.indices, id: \.self) { index in
                            let attempt = allowances.log[index]
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(verbatim: attempt.label)
                                Text(attempt.ts.formatted(date: .abbreviated, time: .shortened))
                                    .foregroundStyle(Color.textSecondary)
                                if attempt.allowed {
                                    AccessNote("Allowed without asking")
                                } else if attempt.why.isEmpty {
                                    AccessNote("Not covered any more")
                                } else {
                                    AccessNote("Not covered any more: \(attempt.why)")
                                }
                            }
                        }
                    }
                }
            } header: {
                Text("Allowed without asking")
            } footer: {
                Text("You can make an allowance only from a card, and it covers exactly that request. It ends on its own or when you remove the access it needs.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
        }
    }

    /// What is not tied to a Google account: the operator's day, devices and Claude.
    private func personalSection(_ access: AccessResponse) -> some View {
        Section {
            if access.eventThreads != nil {
                grantToggle("Event threads", symbol: "calendar.badge.clock", grant: "event_threads",
                            isOn: access.eventThreads == true,
                            note: "Each relevant event on its calendars opens as a thread it prepares, a day ahead.")
                if access.eventThreads == true, let quiet = access.eventThreadsQuiet {
                    grantToggle("Only when there's something to add", symbol: "text.bubble", grant: "event_threads_quiet",
                                isOn: quiet,
                                note: "An event's thread appears once the instance has written something in it.")
                }
            }
            if access.reminders != nil {
                grantToggle("Reminders", symbol: "checklist", grant: "reminders", isOn: access.reminders == true,
                            note: "It may set reminders in SHAFT's own Reminders (not Apple's Reminders app).")
            }
            if access.location != nil { locationRow(isOn: access.location == true) }
            if access.printers == nil, access.printing != nil {   // an older server: one switch
                grantToggle("Your printers", symbol: "printer", grant: "printing", isOn: access.printing == true,
                            note: "It may print a file of its folder on the server Mac's printers when you ask it to.")
            }
            if let remarkable = access.remarkable {
                grantToggle("Your reMarkable", symbol: "pencil.and.scribble", grant: "remarkable",
                            isOn: remarkable.on, note: remarkable.paired
                            ? "It sends documents to your reMarkable instead of printing them, reads back what you write on them, and can move, rename and delete what is there (deleted documents go to its trash)."
                            : "It sends documents to your reMarkable instead of printing them, reads back what you write on them, and can move, rename and delete what is there (deleted documents go to its trash). Pair the tablet first in Settings → reMarkable on the Mac that runs SHAFT.")
            }
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Toggle(isOn: Binding(
                    get: { self.access?.meetingsUnfiled == true },
                    set: { setGrant(.meetingsUnfiled(action: $0 ? "grant" : "revoke")) }
                )) { Label("Meetings without an account", systemImage: "person.2") }
                AccessNote("Ready transcripts of meetings not filed under any account.")
            }
            .disabled(saving)
            if access.claudeNotes != nil {
                grantToggle("Notes from Claude", symbol: "note.text", grant: "claude", isOn: access.claudeNotes == true,
                            note: "Your Claude sessions (Claude Desktop, Claude Code) can leave notes in its inbox; it reads them at its next wake.")
            }
        } header: {
            Text("Personal")
        }
        .listRowBackground(Color.elevated)
    }

    /// "Your location": switching it on also shares this device's location (Settings › Location), so the system asks
    /// for its permission at once instead of the instance never seeing anything; a refused permission shows here with
    /// the way to the system's settings.
    private func locationRow(isOn: Bool) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(
                get: { isOn },
                set: { on in
                    setGrant(AccessGrant(grant: "location", action: on ? "grant" : "revoke")) {
                        if on { locationSharing?.shareForInstanceAccess(using: client) }
                        #if os(iOS)
                        locationSharing?.messageAccessChanged(using: client)
                        #endif
                    }
                }
            )) { Label("Your location", systemImage: "location") }
            AccessNote("Where you are, as your iPhone and Mac share it (Settings › Location). Switching it on shares this device's location too.")
            if isOn, let locationSharing {
                if locationSharing.isEnabled {
                    LocationPermissionHelp().environment(locationSharing)
                } else if !saving {
                    AccessNote(locationSharing.deletionPending
                               ? LocalizedStringKey("This device shares its location again once its earlier history is deleted.")
                               : LocalizedStringKey("This device does not share its location: turn it on in Settings › Location."))
                }
            }
        }
        .disabled(saving)
    }

    private func grantToggle(_ title: LocalizedStringKey, symbol: String, grant: String, isOn: Bool,
                             note: LocalizedStringKey) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(
                get: { isOn },
                set: { setGrant(AccessGrant(grant: grant, action: $0 ? "grant" : "revoke")) }
            )) { Label(title, systemImage: symbol) }
            AccessNote(note)
        }
        .disabled(saving)
    }

    private func appleRemindersSection(_ appleReminders: AppleRemindersAccess) -> some View {
        let ready = appleReminders.state == "ready"
        let multipleAccounts = Set(appleReminders.lists.map(\.account).filter { !$0.isEmpty }).count > 1
        let shownLists = ready ? appleReminders.lists : appleReminders.lists.filter(\.granted)
        return Section {
            if !ready {
                AppleRemindersPermission(reminders: appleReminders, client: client) {
                    try await refreshAppleReminders()
                }
                .disabled(saving)
            }
            if ready || appleReminders.all {
                Toggle(isOn: Binding(
                    get: { self.access?.appleReminders?.all == true },
                    set: { setGrants(AccessChanges.appleReminders(appleReminders, on: $0)) }
                )) {
                    Label("All lists", systemImage: "checklist")
                }
                .disabled(saving || (!ready && !appleReminders.all))
            }
            if !appleReminders.all {
                if ready, shownLists.isEmpty, error == nil {
                    Text("No lists in Reminders.").foregroundStyle(Color.textSecondary)
                }
                ForEach(shownLists) { list in
                    Toggle(isOn: Binding(
                        get: { self.access?.appleReminders?.lists.first { $0.id == list.id }?.granted == true },
                        set: { setGrants(AccessChanges.appleReminders(appleReminders, id: list.id, on: $0)) }
                    )) {
                        Label {
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(list.name)
                                if let detail = AppleRemindersListFormat.detail(list, multipleAccounts: multipleAccounts,
                                                                                ready: ready) {
                                    Text(detail).font(.caption).foregroundStyle(Color.textSecondary)
                                }
                            }
                        } icon: {
                            Image(systemName: "list.bullet")
                        }
                    }
                    .disabled(saving || (!ready && !list.granted))
                }
            }
        } header: {
            Text("Apple Reminders")
        } footer: {
            Text("It reads and changes these lists in Apple's Reminders app, for example your shopping list. Changes reach your iPhone and other devices through iCloud, and everyone a list is shared with sees them.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func foldersSection(_ folders: [AccessResponse.SharedFolder]) -> some View {
        let canChooseMode = access?.foldersWritable == true
        return Section {
            if let folderChangeError {
                Text(folderChangeError)
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            sharedFolders(folders, canChooseMode: canChooseMode)
        } header: {
            Text("Shared folders")
        } footer: {
            Group {
                if canChooseMode {
                    Text("New folders are read-only. With Read and write, the instance can also change, add and delete files inside that folder only. It sees each folder as shared/<name>/. Changes apply from its next run.")
                } else {
                    Text("Read-only; it sees each one as shared/<name>/ from its next run.")
                }
            }
            .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    /// The server Mac's printers, one switch each: the instance prints only on the ones switched on.
    private func printersSection(_ printers: [AccessResponse.Printer], problem: String?) -> some View {
        Section {
            if printers.isEmpty, problem == nil, error == nil {
                Text("No printers on the server Mac.").foregroundStyle(Color.textSecondary)
            }
            ForEach(printers) { printer in
                Toggle(isOn: Binding(
                    get: { self.access?.printers?.first { $0.name == printer.name }?.granted == true },
                    set: { setGrant(.printer(printer.name, action: $0 ? "grant" : "revoke")) }
                )) {
                    Label(printer.present ? (printer.default ? "\(printer.title) (default)" : printer.title)
                          : "\(printer.title) (no longer on the Mac)", systemImage: "printer")
                }
                .disabled(saving)
            }
            if let problem {
                LoadWarnings(String(localized: "Printers: \(problem)")) { await load() }
            }
        } header: {
            Text("Printers")
        } footer: {
            Text("It prints a file of its folder only on the printers switched on, when you ask it to.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func shortcutsSection(_ access: AccessResponse, available: [AccessResponse.Shortcut]) -> some View {
        Section {
            let rows = shortcutRows(available, granted: access.shortcuts ?? [])
            if rows.isEmpty, access.shortcutsProblem == nil, error == nil {
                Text("No shortcuts on the server Mac.").foregroundStyle(Color.textSecondary)
            }
            ForEach(rows, id: \.id) { shortcut in
                Toggle(isOn: Binding(
                    get: { self.access?.shortcuts?.contains { $0.id == shortcut.id } == true },
                    set: { setGrant(.shortcut(id: shortcut.id, action: $0 ? "grant" : "revoke")) }
                )) {
                    Label(shortcut.gone ? "\(shortcut.name) (no longer on the Mac)" : shortcut.name,
                          systemImage: "square.on.square")
                }
                .disabled(saving)
            }
            if let problem = access.shortcutsProblem {
                LoadWarnings(String(localized: "Shortcuts: \(problem)")) { await load() }
            }
        } header: {
            Text("Shortcuts")
        } footer: {
            Text("A granted shortcut runs on the server Mac, as you, whenever it chooses.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func tailnetSection(_ tailnet: AccessResponse.Tailnet) -> some View {
        Section {
            ForEach(tailnet.hosts.indices, id: \.self) { index in
                let host = tailnet.hosts[index]
                let hostPort = "\(host.host):\(host.port)"
                HStack(spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(hostPort)
                        if host.keys.isEmpty {
                            Text("No key names this host: its requests are refused until one does.")
                                .font(.caption)
                                .foregroundStyle(Color.warning)
                        } else {
                            Text("Keys: \(host.keys.joined(separator: ", "))")
                                .font(.caption)
                                .foregroundStyle(Color.textSecondary)
                        }
                    }
                    if tailnet.editable {
                        Spacer()
                        Button("Revoke", role: .destructive) { setGrant(.tailnet(hostPort, action: "revoke")) }
                            .buttonStyle(.borderless)
                            .disabled(saving)
                    }
                }
            }
            if tailnet.editable {
                let hostPort = tailnetHost.trimmingCharacters(in: .whitespacesAndNewlines)
                HStack(spacing: Design.Space.s8) {
                    TextField("host:port", text: $tailnetHost, prompt: Text("box.tailnet-name.ts.net:443"))
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        #endif
                    Button("Grant") { setGrant(.tailnet(hostPort)) { tailnetHost = "" } }
                        .buttonStyle(.borderless)
                        .disabled(hostPort.isEmpty)
                }
                .disabled(saving)
            } else {
                Text("Set in the server's environment, which wins over the settings file: change it there.")
                    .foregroundStyle(Color.textSecondary)
            }
            if let problem = tailnet.problem {
                Text(problem).foregroundStyle(Color.warning)
            }
            if !tailnet.notLive.isEmpty {
                let services = tailnet.notLive.joined(separator: ", ")
                Text("Saved, not live yet in \(services): restart them (Settings › Server) for conversations; cycles pick it up at their next start.")
                    .foregroundStyle(Color.textSecondary)
            }
        } header: {
            Text("Tailnet hosts")
        } footer: {
            Text("It may call these hosts of your tailnet only through http_request, with one of its keys that names the host; its sandbox never reaches them.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    @ViewBuilder
    private func sharedFolders(_ folders: [AccessResponse.SharedFolder], canChooseMode: Bool) -> some View {
        if folders.isEmpty, error == nil {
            Text("No shared folders.").foregroundStyle(Color.textSecondary)
        }
        ForEach(folders, id: \.label) { folder in
            let basename = URL(fileURLWithPath: folder.path).lastPathComponent
            let name = basename.isEmpty ? folder.label : basename
            let folderLabel = Label {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(name)
                    Text(folder.path)
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                    if let reason = folder.readOnlyBecause {
                        Text(reason)
                            .font(.caption)
                            .foregroundStyle(Color.warning)
                            .lineLimit(nil)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Text("as shared/\(folder.label)/")
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                }
            } icon: {
                Image(systemName: "folder")
            }
            .accessibilityElement(children: .combine)
            let stopSharing = Button("Stop sharing", role: .destructive) { setGrant(.folderRevoke(folder.path)) }
                .buttonStyle(.borderless)
                .disabled(saving)
            if canChooseMode {
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    folderLabel
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: Design.Space.s12) {
                            folderModePicker(folder)
                            stopSharing
                        }
                        VStack(alignment: .leading, spacing: Design.Space.s8) {
                            folderModePicker(folder)
                            stopSharing
                        }
                    }
                }
                .confirmationDialog("Let \(instance) change files in \"\(name)\"?", isPresented: Binding(
                    get: { pendingWritableFolder?.path == folder.path },
                    set: { if !$0, pendingWritableFolder?.path == folder.path { pendingWritableFolder = nil } }
                ), titleVisibility: .visible, presenting: pendingWritableFolder) { pending in
                    Button("Allow changes") { setGrant(.folder(pending.path, writable: true)) }
                    Button("Cancel", role: .cancel) {}
                } message: { pending in
                    Text("It can change, add and delete files in \(pending.path), from its next run. SHAFT keeps no old version of them.")
                }
            } else {
                LabeledContent { stopSharing } label: { folderLabel }
            }
        }
        #if os(macOS)
        Group {
            switch serverIsThisMac {
            case true?: Button("Add Folder…", action: chooseFolders).disabled(saving)
            case false?: serverFolderEntry
            case nil: ProgressView().controlSize(.small)
            }
        }
        .task { serverIsThisMac = await instances.serverIsThisMac() }   // on this row, never the Section (bug 2026-12-02)
        #else
        serverFolderEntry
        #endif
    }

    private func folderModePicker(_ folder: AccessResponse.SharedFolder) -> some View {
        Picker("Access for \(folder.label)", selection: Binding(
            get: { self.access?.folders?.first { $0.path == folder.path }?.write == true },
            set: { writable in
                if writable {
                    if self.access?.folders?.first(where: { $0.path == folder.path })?.write != true {
                        pendingWritableFolder = folder
                    }
                } else {
                    setGrant(.folder(folder.path, writable: false))
                }
            }
        )) {
            Text("Read only").tag(false)
            Text("Read and write").tag(true)
        }
        .labelsHidden()
        .accessibilityLabel("Access for \(folder.label)")
        .pickerStyle(.menu)
        .controlSize(.small)
        .disabled(saving)
    }

    private var serverFolderEntry: some View {
        let trimmedPath = folderPath.trimmingCharacters(in: .whitespacesAndNewlines)
        return HStack {
            TextField("Folder path on the server Mac", text: $folderPath)
            Button("Share") {
                setGrant(.folder(trimmedPath)) { folderPath = "" }
            }
            .buttonStyle(.borderless)
            .disabled(trimmedPath.isEmpty)
        }
        .disabled(saving)
    }

    #if os(macOS)
    private func chooseFolders() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.canCreateDirectories = false
        panel.prompt = "Share"
        panel.message = "Choose folders \(instance) may read."
        if panel.runModal() == .OK {
            setGrants(panel.urls.map { .folder($0.path) })
        }
    }
    #endif

    /// The server Mac's shortcuts, then any granted one not among them (so it can still be revoked): `gone` only when the
    /// server says it is no longer on the Mac, not when the list could not be read.
    private func shortcutRows(_ available: [AccessResponse.Shortcut],
                              granted: [AccessResponse.ShortcutGrant]) -> [(id: String, name: String, gone: Bool)] {
        let here = Set(available.map(\.id))
        return available.map { ($0.id, $0.name, false) } + granted.filter { !here.contains($0.id) }.map { ($0.id, $0.name, $0.present == false) }
    }

    private func setGrant(_ grant: AccessGrant, onSuccess: (() -> Void)? = nil) {
        let archive = grant.grant == "archive"
        guard !archive || error == nil && access?.archive != nil else { return }
        setGrants([grant], reloadOnFailure: archive, onSuccess: onSuccess)
    }

    private func setGrants(_ grants: [AccessGrant], reloadOnFailure: Bool = false, onSuccess: (() -> Void)? = nil) {
        guard !saving, !grants.isEmpty else { return }
        let changesAppleReminders = grants.contains { $0.grant == "apple_reminders" }
        let changesFolders = grants.allSatisfy { $0.grant == "folder" }
        if changesAppleReminders { appleRemindersGrantVersion += 1 }
        if changesFolders { folderChangeError = nil }
        saving = true
        revision += 1
        changeError = nil
        Task {
            defer {
                if changesAppleReminders { appleRemindersGrantVersion += 1 }
                saving = false
            }
            do {
                for grant in grants {
                    access = try await client.grantAccess(instance, grant)
                    revision += 1
                }
                onSuccess?()
            } catch {
                let message = APIError.from(error)?.message ?? error.localizedDescription
                if changesFolders {
                    folderChangeError = message
                } else {
                    changeError = message
                }
                if reloadOnFailure {
                    revision += 1
                    await load()
                }
            }
        }
    }
}

private struct AllowanceRow: View {
    let allowance: AccessResponse.Allowances.Active
    let saving: Bool
    let stop: () -> Void
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Label {
                Text(verbatim: allowance.label)
            } icon: {
                Image(systemName: symbol)
            }
            DisclosureGroup(isExpanded: $expanded) {
                Text(verbatim: allowance.detail)
                    .font(.body.monospaced())
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            } label: {
                if expanded {
                    Text("Request details")
                } else {
                    Text(verbatim: allowance.detail)
                        .font(.body.monospaced())
                        .lineLimit(2)
                }
            }
            let expiry = allowance.expires.formatted(date: .abbreviated, time: .shortened)
            AccessNote("\(allowance.used) of \(allowance.uses) runs used · until \(expiry)")
            Button("Stop", action: stop)
                .buttonStyle(.borderless)
                .foregroundStyle(Color.danger)
                .accessibilityLabel("Stop allowing \(allowance.label)")
                .disabled(saving)
        }
    }

    private var symbol: String {
        switch allowance.app {
        case "shortcut": "square.stack"
        case "ssh": "terminal"
        default: "checkmark.circle"
        }
    }
}

private struct MessengerAccountAccess: View {
    let messenger: AccessResponse.Messenger
    let client: APIClient
    let setGrants: ([AccessGrant]) -> Void
    let refresh: () async throws -> Bool

    /// Years of conversations can be many hundreds: the recent ones, then the search.
    private static let shownAtOnce = 30

    @State private var chats: [MessengerChats.Chat]?
    @State private var error: String?
    @State private var query = ""
    @State private var attempt = 0

    private var ready: Bool { messenger.state == "ready" }
    private var listsChats: Bool { ready && !messenger.all }

    var body: some View {
        if !ready {
            MessengerPermission(messenger: messenger, client: client, refresh: refresh)
        }
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle("Every conversation", isOn: Binding(
                get: { messenger.all },
                set: { setGrants(AccessChanges.messenger(app: messenger, on: $0)) }
            ))
            .disabled(!ready && !messenger.all)
            AccessNote("Includes future conversations.")
        }
        .task(id: listsChats ? attempt : nil) {
            chats = nil
            error = nil
            if listsChats { await loadChats() }
        }
        if !messenger.all { chatRows }
        AccessNote("Access is read-only. It never sends messages or marks them as read. What it reads goes to the instance's model provider. Revoking access deletes its downloaded files.")
    }

    @ViewBuilder
    private var chatRows: some View {
        let listed = ready ? chats ?? [] : []
        let listedIDs = Set(listed.map(\.id))
        let granted = Set(messenger.chats.map(\.id))
        let shown = listed.filter { matches($0.name) }
        // A grant can outlive an archived conversation or a reader permission. Keep it revocable.
        let unlisted = messenger.chats.filter { !listedIDs.contains($0.id) && matches($0.name) }
        if ready {
            if let error {
                Text(error).foregroundStyle(Color.warning)
                Button("Try again") { attempt += 1 }
            } else if chats == nil {
                ProgressView("Loading conversations…")
            } else if listed.isEmpty && messenger.chats.isEmpty {
                AccessNote("No conversations found.")
            } else {
                TextField("Search conversations", text: $query)
                if shown.isEmpty && unlisted.isEmpty { AccessNote("No matching conversations.") }
            }
        }
        ForEach(shown.filter { granted.contains($0.id) }) { chat in
            chatToggle(chat)
        }
        ForEach(unlisted) { chat in
            chatToggle(id: chat.id, name: chat.name, symbol: "bubble.left", last: nil)
        }
        let others = shown.filter { !granted.contains($0.id) }
        ForEach(others.prefix(Self.shownAtOnce)) { chat in
            chatToggle(chat)
        }
        if others.count > Self.shownAtOnce {
            AccessNote("\(others.count - Self.shownAtOnce) more: search by name to find them.")
        }
    }

    private func matches(_ name: String) -> Bool {
        !ready || chats == nil || query.isEmpty || name.localizedStandardContains(query)
    }

    private func chatToggle(_ chat: MessengerChats.Chat) -> some View {
        chatToggle(id: chat.id, name: chat.name, symbol: chat.kind == "group" ? "person.2" : "person", last: chat.last)
    }

    private func chatToggle(id: String, name: String, symbol: String, last: String?) -> some View {
        Toggle(isOn: Binding(
            get: { messenger.chats.contains { $0.id == id } },
            set: { setGrants(AccessChanges.messenger(app: messenger, id: id, on: $0)) }
        )) {
            Label {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(name)
                    if let last { Text(last).font(.caption).foregroundStyle(Color.textSecondary) }
                }
            } icon: {
                Image(systemName: symbol)
            }
        }
    }

    private func loadChats() async {
        error = nil
        do {
            let answer = try await client.messengerChats(messenger.id)
            if !Task.isCancelled { chats = answer.chats }
        } catch {
            if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
        }
    }
}

private struct GoogleAccountAccess: View {
    let client: APIClient
    let instance: String
    let account: AccessResponse.GoogleAccount
    let access: AccessResponse
    let refresh: () async -> Void
    let addDocument: (AccessGrant, @escaping () -> Void) -> Void
    let setGrants: ([AccessGrant]) -> Void

    @State private var choosingLabels = false
    @State private var choosingWatchLabels = false
    @State private var draftsWithoutMail = false
    @State private var labels: [String]?
    @State private var labelsError: String?
    @State private var showsCalendars = false
    @State private var calendars: [GoogleCalendars.Calendar]?
    @State private var calendarsError: String?
    /// A refusal's steps from the labels or calendars lookup (a login Google no longer takes): shown as buttons.
    @State private var lookupFix: GoogleFix?
    @State private var confirmingMailbox = false
    @State private var confirmingDrive = false
    @State private var documentLink = ""

    private static func fix(of error: any Error) -> GoogleFix? {
        if case .server(_, let refusal)? = error as? APIError { return refusal.fix }
        return nil
    }

    private var alias: String { account.alias }
    private var heldMailMode: AccessChanges.MailMode { AccessChanges.mailMode(alias: alias, current: access) }
    private var mailMode: AccessChanges.MailMode {
        heldMailMode == .off && choosingLabels ? .labels : heldMailMode
    }
    private var draftsOn: Bool {
        heldMailMode == .off ? draftsWithoutMail : AccessChanges.mailDraftsOn(alias: alias, current: access)
    }
    private var driveReach: AccessChanges.DriveReach { AccessChanges.driveReach(alias: alias, current: access) }

    var body: some View {
        if let fix = account.fix ?? lookupFix { GoogleFixRow(fix: fix, refresh: refresh) }
        mailRows
        DisclosureGroup(isExpanded: $showsCalendars.uxDisclosure()) {
            calendarRows
        } label: {
            Label("Calendar", systemImage: "calendar")
        }
        .task(id: showsCalendars) {
            if showsCalendars, calendars == nil { await loadCalendars() }
        }
        driveRow
        documentsRows
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(
                get: { access.chat.contains { $0.account == alias } },
                set: { setGrants(AccessChanges.chat(alias: alias, on: $0)) }
            )) { Label("Google Chat", systemImage: "bubble.left.and.bubble.right") }
            footer("Revoking Google Chat deletes its downloaded copies.")
            #if os(macOS)
            chatDrafts
            if canSignChat { chatSignature }
            #endif
        }
        #if os(iOS)
        VStack(alignment: .leading, spacing: Design.Space.s4) { chatDrafts }
        if canSignChat { VStack(alignment: .leading, spacing: Design.Space.s4) { chatSignature } }
        #endif
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(
                get: { access.meetings?.contains { $0.account == alias } == true },
                set: { setGrants([.meetings(alias: alias, action: $0 ? "grant" : "revoke")]) }
            )) { Label("Meetings", systemImage: "person.2") }
            footer("Every ready transcript filed under this account.")
        }
    }

    @ViewBuilder
    private var chatDrafts: some View {
        Toggle(isOn: Binding(
            get: { AccessChanges.chatDraftsOn(alias: alias, current: access) },
            set: { setGrants(AccessChanges.chatDrafts(alias: alias, on: $0, current: access)) }
        )) { Label("Chat drafts you send", systemImage: "paperplane") }
        footer("It may write Chat messages for you. Each is sent as you only when you press Send as me on its card or ask it to send it.")
    }

    /// Only with drafts on, and from a server that knows the option.
    private var canSignChat: Bool {
        access.chat.contains { $0.account == alias && $0.send == true && $0.signed != nil }
    }

    @ViewBuilder
    private var chatSignature: some View {
        Toggle(isOn: Binding(
            get: { AccessChanges.chatSignedOn(alias: alias, current: access) },
            set: { setGrants(AccessChanges.chatSigned(alias: alias, on: $0, current: access)) }
        )) { Label("Say who sent it", systemImage: "signature") }
        let name = instance.prefix(1).uppercased() + String(instance.dropFirst())
        footer("Each message it sends opens with [Sent by \(name)], so people know it came from the instance.")
    }

    @ViewBuilder
    private var mailRows: some View {
        let showsLabels = mailMode == .labels
        let showsMail = mailMode != .off
        let readLabels = access.mail.filter { $0.account == alias && !$0.isWholeMailbox }.map(\.label)
        Picker(selection: Binding(get: { mailMode }, set: chooseMailMode)) {
            Text("Off").tag(AccessChanges.MailMode.off)
            Text("Chosen labels").tag(AccessChanges.MailMode.labels)
            Text("Whole mailbox").tag(AccessChanges.MailMode.all)
        } label: {
            Label("Mail", systemImage: "envelope")
        }
        .confirmationDialog("Allow whole mailbox?", isPresented: $confirmingMailbox, titleVisibility: .visible) {
            Button("Allow whole mailbox") {
                setGrants(AccessChanges.mailMode(alias: alias, to: .all, current: access,
                                                 writableWhenEmpty: draftsWithoutMail))
            }
        } message: {
            Text("\(instance) will read every email of \(account.address) except drafts, spam and trash.")
        }
        .task(id: showsMail) {
            if showsMail, labels == nil { await loadLabels() }
        }
        if showsLabels {
            let available = labels ?? []
            LabelChecklist(
                title: "Labels it reads",
                labels: available + readLabels.filter { !available.contains($0) },
                chosen: readLabels,
                set: { label, on in
                    choosingLabels = true
                    draftsWithoutMail = draftsOn
                    setGrants(AccessChanges.mailLabel(alias: alias, label: label, on: on, current: access,
                                                      writableWhenEmpty: draftsWithoutMail))
                }
            )
            .padding(.leading, Design.Space.s24)   // under Mail: its labels, not rows of their own
            labelsStatus
        }
        if showsMail {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Toggle(isOn: Binding(
                    get: { draftsOn },
                    set: { on in
                        draftsWithoutMail = on
                        setGrants(AccessChanges.mailDrafts(alias: alias, on: on, current: access))
                    }
                )) { Label("Drafts", systemImage: "square.and.pencil") }
                footer("It may leave drafts for you to send; it never sends.")
            }
            mailWatchRows(candidates: mailMode == .all ? labels ?? [] : readLabels)
        }
    }

    @ViewBuilder
    private func mailWatchRows(candidates: [String]) -> some View {
        let held = (access.mailWatch ?? []).filter { $0.account == alias }.map(\.label)
        let showsChosen = choosingWatchLabels || !held.isEmpty
        Group {
            Picker("Watch", selection: Binding(
                get: { showsChosen },
                set: { chosen in
                    choosingWatchLabels = chosen
                    if !chosen { setGrants([.mailWatch(alias: alias, action: "revoke")]) }
                }
            )) {
                Text("Every label it reads").tag(false)
                Text("Chosen labels").tag(true)
            }
            if showsChosen {
                LabelChecklist(
                    title: "Labels it watches",
                    labels: candidates + held.filter { !candidates.contains($0) },
                    chosen: held,
                    set: { label, on in
                        if !on { choosingWatchLabels = false }
                        setGrants([.mailWatch(alias: alias, label: label, action: on ? "grant" : "revoke")])
                    }
                )
                if held.isEmpty {
                    Text("Until you pick one, it is told about every label it reads.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                if mailMode == .all { labelsStatus }
            }
            footer("Which new mail it is told about, when its mail watch is on (Watches). It still reads all the mail allowed above.")
        }
        .padding(.leading, Design.Space.s24)
    }

    @ViewBuilder
    private var labelsStatus: some View {
        if let labelsError {
            Text(labelsError).foregroundStyle(Color.warning)
            Button("Try again") { Task { await loadLabels() } }
        } else if labels == nil {
            ProgressView("Loading labels…")
        }
    }

    private func chooseMailMode(_ mode: AccessChanges.MailMode) {
        guard mode != mailMode else { return }
        if mode == .all {
            confirmingMailbox = true
        } else {
            if mode == .off { choosingWatchLabels = false }
            draftsWithoutMail = mode == .labels && draftsOn
            choosingLabels = mode == .labels
            setGrants(AccessChanges.mailMode(alias: alias, to: mode, current: access))
        }
    }

    @ViewBuilder
    private var calendarRows: some View {
        let held = access.calendar.filter { $0.account == alias }
        let available = calendars ?? []
        let ids = Set(available.map(\.id))
        ForEach(available) { calendar in
            calendarRow(id: calendar.id, title: calendar.primary ? "\(calendar.title) (primary)" : calendar.title)
        }
        ForEach(held.filter { !ids.contains($0.calendar) }, id: \.calendar) { calendar in
            calendarRow(id: calendar.calendar, title: calendar.name)
        }
        if let calendarsError {
            Text(calendarsError).foregroundStyle(Color.warning)
            Button("Try again") { Task { await loadCalendars() } }
        } else if calendars == nil {
            ProgressView("Loading calendars…")
        }
    }

    @ViewBuilder
    private func calendarRow(id: String, title: String) -> some View {
        let held = access.calendar.first { $0.account == alias && $0.calendar == id }
        Toggle(title, isOn: Binding(
            get: { held != nil },
            set: { setGrants(AccessChanges.calendar(alias: alias, id: id, on: $0, writable: false, current: access)) }
        ))
        if let held {
            Toggle("Can change events", isOn: Binding(
                get: { held.write },
                set: { setGrants(AccessChanges.calendar(alias: alias, id: id, on: true, writable: $0, current: access)) }
            ))
        }
    }

    private var driveRow: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Picker(selection: Binding(get: { driveReach }, set: { reach in
                if reach == .all, driveReach != .all {
                    confirmingDrive = true
                } else {
                    setGrants(AccessChanges.drive(alias: alias, reach: reach, current: access))
                }
            })) {
                Text("Off").tag(AccessChanges.DriveReach.off)
                Text("Its own files").tag(AccessChanges.DriveReach.own)
                Text("Also files shared with it").tag(AccessChanges.DriveReach.all)
            } label: {
                Label("Drive", systemImage: "doc.on.doc")
            }
            .confirmationDialog("Allow shared Drive files?", isPresented: $confirmingDrive, titleVisibility: .visible) {
                Button("Allow shared files") {
                    setGrants(AccessChanges.drive(alias: alias, reach: .all, current: access))
                }
            } message: {
                Text("Files that strangers share with \(account.address) will also reach \(instance).")
            }
            footer("Revoking Drive deletes its downloaded copies.")
        }
    }

    private var documentsRows: some View {
        let hasScope = account.scopes.contains("drive.file")
        let link = documentLink.trimmingCharacters(in: .whitespacesAndNewlines)
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            Label(GoogleDocumentsAccessCopy.title, systemImage: "doc.text")
            footer(GoogleDocumentsAccessCopy.explanation)
            ForEach(AccessChanges.docs(alias: alias, current: access), id: \.file) { document in
                HStack {
                    Text(verbatim: document.name)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button("Remove") {
                        setGrants([AccessChanges.document(alias: alias, linkOrID: document.file, on: false)])
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("Remove \(document.name)")
                }
            }
            #if os(macOS)
            GoogleDocumentsPicker(alias: alias, instance: instance, hasScope: hasScope, refresh: refresh)
                .buttonStyle(.borderless)
            #else
            footer(GoogleDocumentsAccessCopy.chooseOnServer)
            #endif
            if account.address.isEmpty {
                footer("Sign in to this Google account to add documents.")
            }
            HStack {
                TextField("Google Doc link or ID", text: $documentLink)
                Button("Add") {
                    addDocument(AccessChanges.document(alias: alias, linkOrID: link, on: true)) {
                        if documentLink.trimmingCharacters(in: .whitespacesAndNewlines) == link { documentLink = "" }
                    }
                }
                .buttonStyle(.borderless)
                .disabled(link.isEmpty)
                .accessibilityLabel("Add Google Doc")
            }
            .disabled(!hasScope)
        }
    }

    private func footer(_ text: LocalizedStringKey) -> some View {
        AccessNote(text)
    }

    private func loadLabels() async {
        labelsError = nil
        do {
            let answer = try await client.googleLabels(alias)
            if !Task.isCancelled { labels = answer.labels }
        } catch {
            if !Task.isCancelled {
                labelsError = APIError.from(error)?.message
                lookupFix = Self.fix(of: error) ?? lookupFix
            }
        }
    }

    private func loadCalendars() async {
        calendarsError = nil
        do {
            let answer = try await client.googleCalendars(alias)
            if !Task.isCancelled { calendars = answer.calendars }
        } catch {
            if !Task.isCancelled {
                calendarsError = APIError.from(error)?.message
                lookupFix = Self.fix(of: error) ?? lookupFix
            }
        }
    }
}

/// A Google account card's header: its initial in a colour of its own, its name and address, and what it grants.
private struct GoogleAccountHeader: View {
    let account: AccessResponse.GoogleAccount
    let parts: [String]
    let open: Bool

    /// Fixed per alias (never `hashValue`, which changes each launch), so an account keeps its colour everywhere.
    private var tint: Color {
        let palette: [Color] = [.blue, .teal, .orange, .purple, .pink, .green, .indigo]
        return palette[account.alias.unicodeScalars.reduce(0) { $0 + Int($1.value) } % palette.count]
    }

    var body: some View {
        HStack(spacing: Design.Space.s12) {
            Text(account.alias.first.map { String($0).uppercased() } ?? "?")
                .font(.headline)
                .foregroundStyle(.white)
                .frame(width: 34, height: 34)
                .background(tint.gradient, in: Circle())
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(account.alias).font(.headline)
                Text(account.address.isEmpty ? "Not signed in" : account.address)
                    .font(.subheadline)
                    .foregroundStyle(account.address.isEmpty ? Color.warning : Color.textSecondary)
                Text(parts.isEmpty ? "Nothing granted" : parts.joined(separator: " · "))
                    .font(.caption)
                    .foregroundStyle(parts.isEmpty ? Color.textSecondary : Color.primary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: Design.Space.s8)
            Image(systemName: "chevron.right")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Color.textSecondary)
                .rotationEffect(.degrees(open ? 90 : 0))
        }
        .padding(.vertical, Design.Space.s4)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}

/// The line under an access row saying what it lets the instance do.
struct AccessNote: View {
    let text: LocalizedStringKey
    init(_ text: LocalizedStringKey) { self.text = text }

    var body: some View {
        Text(text).font(.footnote).foregroundStyle(Color.textSecondary)
    }
}

/// Keep unfinished edits until the server accepts them.
private struct SettingTextRow: View {
    let store: InstanceSettingsStore
    let field: SettingField
    let label: String
    @FocusState private var focused: Bool

    private var serverText: String {
        guard let settings = store.settings else { return "" }
        switch field {
        case .wakeInterval: return String(settings.wakeInterval.value)
        case .cloudCap: return settings.cloudCap.value.map { String($0) } ?? ""
        case .operatorName: return settings.operatorName.value
        default: return ""
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack {
                LabeledContent(label) {
                    TextField(label, text: Binding(get: { store.drafts[field] ?? serverText }, set: { store.drafts[field] = $0; store.inputErrors[field] = nil }), prompt: Text(field == .cloudCap ? "Default" : field == .operatorName ? "Not set" : label))
                        .labelsHidden()
                        .multilineTextAlignment(.trailing)
                        .focused($focused)
                        #if os(macOS)
                        .textFieldStyle(.roundedBorder)
                        .frame(maxWidth: 220)
                        #endif
                        #if os(iOS)
                        .keyboardType(field == .wakeInterval ? .numberPad : field == .cloudCap ? .decimalPad : .default)
                        #endif
                        .onSubmit(submit)
                }
                if store.saving == field { ProgressView().controlSize(.small) }
            }
            if let inputError = store.inputErrors[field] { Text(inputError).font(.footnote).foregroundStyle(Color.warning) }
        }
        .onChange(of: focused) { if !focused { submit() } }
        .onDisappear(perform: submit)
    }

    private func submit() {
        guard let text = store.drafts[field], text != serverText else { return }
        let value: SettingValue
        switch field {
        case .wakeInterval:
            guard let minutes = Int(text.trimmingCharacters(in: .whitespaces)), minutes >= 0 else {
                store.inputErrors[field] = "Enter a whole number of minutes, 0 or more."
                return
            }
            value = .int(minutes)
        case .cloudCap:
            let amount = text.trimmingCharacters(in: .whitespaces)
            if amount.isEmpty { value = .null }
            else {
                guard let dollars = Double(amount), dollars.isFinite else {
                    store.inputErrors[field] = "Enter a dollar amount."
                    return
                }
                value = .double(dollars)
            }
        default: value = .string(text)
        }
        Task {
            if await store.save(field, value: value), store.drafts[field] == text { store.drafts[field] = nil }
        }
    }
}

/// What the Voice pane loaded and what its last actions reported, kept across pane changes.
@Observable
@MainActor
final class VoiceSettingsModel {
    var voices: VoicesResponse?
    var loadError: String?
    var rowErrors: [String: String] = [:]
    var pending: String?
}

/// The shared voice preferences and proposals, with failures kept beside the action that failed.
private struct VoiceSettingsSection: View {
    let store: InstanceSettingsStore
    let client: APIClient
    let settings: InstanceSettings
    /// Owned by the settings sheet: an action still running when its pane is left reports here, seen on return.
    let model: VoiceSettingsModel
    @State private var picking: VoiceLanguage?
    @State private var rejecting: String?
    @State private var reason = ""
    #if os(iOS)
    @State private var checkingEcho = false
    #endif

    var body: some View {
        Section("Voice") {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Toggle("Voice mode", isOn: Binding(
                    get: { store.settings?.voiceMode.value == "on" },
                    set: { save(.voiceMode, value: $0 ? "on" : "off") }
                ))
                errorRow(SettingField.voiceMode.rawValue)
            }
            .task {
                await load()                                  // shown at once: listing this device's voices can take long
                await VoiceReporter.report(client: client)
                await load()
            }
            .sheet(isPresented: Binding(get: { picking != nil }, set: { if !$0 { picking = nil } })) {
                if let language = picking {
                    VoicePicker(client: client, instance: store.instance, language: language) { model.voices = $0 }
                        .sheetFrame()
                }
            }
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                if let choices = settings.voiceEffort.choices {
                    Picker("Voice-turn effort", selection: Binding(
                        get: { store.settings?.voiceEffort.value ?? "" },
                        set: { save(.voiceEffort, value: $0) }
                    )) {
                        if !choices.contains(settings.voiceEffort.value) {
                            Text(effortLabel(settings.voiceEffort.value)).tag(settings.voiceEffort.value)
                        }
                        ForEach(choices, id: \.self) { Text(effortLabel($0)).tag($0) }
                    }
                } else {
                    LabeledContent("Voice-turn effort", value: effortLabel(settings.voiceEffort.value))
                    Text("Effort choices are unavailable.").font(.footnote).foregroundStyle(Color.textSecondary)
                }
                errorRow(SettingField.voiceEffort.rawValue)
            }
            if let voices = model.voices {
                ForEach(VoiceLanguage.allCases, id: \.self) { language in
                    languageRow(language, voices: voices)
                }
                if voices.speed != nil { speedRow(voices) }      // a server older than the setting sends none
                if let emotion = voices.emotion { emotionRow(emotion) }
                if let on = voices.hearsManner { hearsMannerRow(on) }
                ForEach(voices.proposals.filter { $0.state == "open" }, id: \.id) { proposal in
                    proposalRow(proposal)
                }
            } else if let loadError = model.loadError {
                Text(loadError).foregroundStyle(Color.warning)
                Button("Retry voices") { Task { await load() } }
            } else {
                ProgressView("Loading voices…")
            }
            #if os(iOS)
            Button("Echo check…") { checkingEcho = true }
                .sheet(isPresented: $checkingEcho) { EchoTrialView(client: client, instance: store.instance) }
            #endif
        }
        .listRowBackground(Color.elevated)
        .disabled(model.pending != nil)
    }

    private func effortLabel(_ value: String) -> String {
        value.isEmpty ? "Same as typed (\(settings.effort.value ?? "Not set"))" : value
    }

    private func languageRow(_ language: VoiceLanguage, voices: VoicesResponse) -> some View {
        let voice = voices.voices[language.rawValue].flatMap { $0 }
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(language == .en ? "English" : "Italian").font(.headline)
            Text(voice?.name ?? "System voice")
            if let voice {
                Text(voice.by == "operator" ? "chosen by you" : "chosen by \(store.instance)")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            HStack {
                Button { picking = language } label: { Text("Change").quietHitArea() }
                Button { clear(language) } label: { Text("Clear").quietHitArea() }
                    .disabled(voice == nil)
            }
            .buttonStyle(.borderless)
            errorRow(language.rawValue)
        }
    }

    /// How fast the instance speaks, on every device and in every voice (§17).
    private func speedRow(_ voices: VoicesResponse) -> some View {
        let speed = VoiceSpeed.clamped(voices.speed)
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Picker("Speaking speed", selection: Binding(get: { speed }, set: { setSpeed($0) })) {
                if !VoiceSpeed.steps.contains(speed) { Text(VoiceSpeed.label(speed)).tag(speed) }
                ForEach(VoiceSpeed.steps, id: \.self) { Text(VoiceSpeed.label($0)).tag($0) }
            }
            Text("On every device, in the server's voice and in the system voice alike.")
                .font(.footnote).foregroundStyle(Color.textSecondary)
            errorRow("speed")
        }
    }

    private func setSpeed(_ speed: Double) {
        model.pending = "speed"
        model.rowErrors["speed"] = nil
        Task {
            defer { model.pending = nil }
            do { model.voices = try await client.setVoiceSpeed(store.instance, speed: speed) }
            catch { model.rowErrors["speed"] = APIError.from(error)?.message }
        }
    }

    private func emotionRow(_ emotion: VoicesResponse.Emotion) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle("Emotion in the voice", isOn: Binding(get: { emotion.on && emotion.available },
                                                        set: { setEmotion($0) }))
                .disabled(!emotion.available)
            Text(emotion.available
                 ? "The instance chooses the tone of a sentence: happy, sorry, urgent, calm or puzzled. Most stay neutral."
                 : "The chosen voice speaks in one tone. Pick a voice marked “Expresses emotion”.")
                .font(.footnote).foregroundStyle(Color.textSecondary)
            errorRow("emotion")
        }
    }

    private func setEmotion(_ on: Bool) {
        model.pending = "emotion"
        model.rowErrors["emotion"] = nil
        Task {
            defer { model.pending = nil }
            do { model.voices = try await client.setVoiceEmotion(store.instance, on: on) }
            catch { model.rowErrors["emotion"] = APIError.from(error)?.message }
        }
    }

    private func hearsMannerRow(_ on: Bool) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle("Notice how I say it", isOn: Binding(get: { on }, set: { setHearsManner($0) }))
            Text("When you speak, the instance also gets your pauses, stressed words and rising or falling pitch, so it can "
                 + "tell a question from a statement. Measured on this device. No extra audio is kept or sent.")
                .font(.footnote).foregroundStyle(Color.textSecondary)
            errorRow("hears_manner")
        }
    }

    private func setHearsManner(_ on: Bool) {
        model.pending = "hears_manner"
        model.rowErrors["hears_manner"] = nil
        Task {
            defer { model.pending = nil }
            do { model.voices = try await client.setHearsManner(store.instance, on: on) }
            catch { model.rowErrors["hears_manner"] = APIError.from(error)?.message }
        }
    }

    private func proposalRow(_ proposal: VoicesResponse.Proposal) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("\(proposal.name) · \(proposal.language == "en" ? "English" : proposal.language == "it" ? "Italian" : proposal.language)")
                .font(.headline)
            Text("Proposed by \(store.instance)").font(.footnote).foregroundStyle(Color.textSecondary)
            Text(proposal.why)
            if rejecting == proposal.id {
                TextField("Reason (optional)", text: $reason)
                HStack {
                    Button { decide(proposal, accept: false) } label: { Text("Reject proposal").quietHitArea() }
                    Button { rejecting = nil; reason = "" } label: { Text("Cancel").quietHitArea() }
                }
            } else {
                HStack {
                    Button { decide(proposal, accept: true) } label: { Text("Accept").quietHitArea() }
                    Button { rejecting = proposal.id; reason = "" } label: { Text("Reject…").quietHitArea() }
                }
            }
            errorRow(proposal.id)
        }
        .buttonStyle(.borderless)
    }

    @ViewBuilder
    private func errorRow(_ key: String) -> some View {
        if let error = model.rowErrors[key] { Text(error).font(.footnote).foregroundStyle(Color.warning) }
        if model.pending == key { ProgressView().controlSize(.small) }
    }

    private func save(_ field: SettingField, value: String) {
        model.pending = field.rawValue
        model.rowErrors[field.rawValue] = nil
        Task {
            defer { model.pending = nil }
            if !(await store.save(field, value: .string(value))) {
                model.rowErrors[field.rawValue] = store.saveError
            }
        }
    }

    private func load() async {
        do {
            model.voices = try await client.voices(store.instance)
            model.loadError = nil
        } catch { model.loadError = APIError.from(error)?.message }
    }

    private func clear(_ language: VoiceLanguage) {
        model.pending = language.rawValue
        model.rowErrors[language.rawValue] = nil
        Task {
            defer { model.pending = nil }
            do { model.voices = try await client.clearVoice(store.instance, language: language.rawValue) }
            catch { model.rowErrors[language.rawValue] = APIError.from(error)?.message }
        }
    }

    private func decide(_ proposal: VoicesResponse.Proposal, accept: Bool) {
        model.pending = proposal.id
        model.rowErrors[proposal.id] = nil
        let rejectionReason = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            defer { model.pending = nil }
            do {
                model.voices = try await client.decideVoiceProposal(store.instance, id: proposal.id, accept: accept,
                    reason: accept || rejectionReason.isEmpty ? nil : rejectionReason)
                rejecting = nil
                reason = ""
            } catch { model.rowErrors[proposal.id] = APIError.from(error)?.message }
        }
    }
}

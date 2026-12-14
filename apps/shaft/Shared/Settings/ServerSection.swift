import SHAFTKit
import SwiftUI

struct ServerSection: View {
    let store: ServicesStore
    let restarter: ServerRestarter
    @Binding var confirming: String?
    #if os(macOS)
    @Environment(\.serverUpdater) private var updater
    @Environment(\.phoneAccess) private var phoneAccess
    @Environment(\.macMailbox) private var macMailbox
    #endif

    var body: some View {
        Section {
            if store.unsupported {
                Text("This needs a newer SHAFT server.").foregroundStyle(Color.textSecondary)
            } else {
                if let error = store.loadError {
                    Text(error.message).foregroundStyle(Color.warning)
                    Button("Try again") { Task { await store.load() } }.foregroundStyle(Color.brand)
                }
                if store.services.isEmpty && store.loadError == nil { ProgressView() }
                ForEach(store.services.filter { ["api", "scheduler"].contains($0.name) }, id: \.name) { service in
                    serviceRow(service)
                }
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                HStack(spacing: Design.Space.s16) {
                    ServerRestartButton(restarter: restarter).foregroundStyle(Color.brand)
                    ServerRestartNowButton(restarter: restarter)
                }
                .buttonStyle(.borderless)            // two buttons in one row: each takes its own taps
                ServerRestartFeedback(restarter: restarter, showSuccess: true)
            }
            .onChange(of: restarter.completions) { _, _ in Task { await store.load() } }
            #if os(macOS)
            if let updater {
                UpdateServerRows(updater: updater, restarter: restarter).disabled(restarter.phase == .running)
            }
            if let phoneAccess { PhoneAccessRows(access: phoneAccess) }
            if let macMailbox, macMailbox.available { WatchMailboxRow(mailbox: macMailbox) }
            #endif
        } header: { Text("Services") } footer: {
            Text("These restart a service for all instances.").foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func serviceRow(_ service: ServiceStatus) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            LabeledContent(service.name == "api" ? "API" : "Scheduler", value: service.running ? "Running" : "Not running")
            if let started = service.started {
                Text("Started \(Stamp.full(started))").font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if let version = service.version {
                Text("Version \(version)").font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if service.name == "api", !service.busy.isEmpty {
                Text(service.busy).font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if service.name == "scheduler", let drain = service.drain, drain.pending {
                Text("Waiting for: \(drain.waiting.isEmpty ? "runs to end" : drain.waiting.joined(separator: ", "))")
                    .foregroundStyle(Color.textSecondary)
                Button("Cancel") { Task { await store.cancel() } }
                    .foregroundStyle(Color.brand).disabled(restarter.phase == .running)
            } else if store.restarting.contains(service.name) {
                HStack(spacing: Design.Space.s8) {
                    ProgressView().controlSize(.small)
                    Text("Restarting…").foregroundStyle(Color.textSecondary)
                }
            } else {
                Button("Restart") { confirming = service.name }
                    .foregroundStyle(Color.brand).disabled(restarter.phase == .running)
            }
            if let outcome = store.outcome[service.name] {
                switch outcome {
                case .restarted:
                    if let pid = service.pid { Text("Restarted, new process \(String(pid))").foregroundStyle(Color.textSecondary) }
                case .failed(let text): Text(text).foregroundStyle(Color.warning)
                case .unconfirmed:
                    Text("Asked, but no new process has appeared yet.").foregroundStyle(Color.textSecondary)
                    Button("Refresh") { Task { await store.load() } }.foregroundStyle(Color.brand)
                case .waiting: EmptyView()
                }
            }
        }
    }
}

extension EnvironmentValues {
    @Entry var serverRestartFallback: ServerRestarter.LocalFallback? = nil
}

struct ServerRestartButton: View {
    let restarter: ServerRestarter
    @Environment(\.serverRestartFallback) private var localFallback
    @State private var confirming = false

    var body: some View {
        Button("Restart Server") { confirming = true }
            .disabled(restarter.phase == .running)
            .confirmationDialog("Restart all SHAFT services?", isPresented: $confirming, titleVisibility: .visible) {
                Button("Restart Server") { restarter.start(localFallback: localFallback) }
            } message: {
                Text("The server refuses while an instance is replying. The scheduler restarts once its runs end. "
                     + "Restart Now does not wait.")
            }
    }
}

/// Restart Now (docs/app-api.md §15.2): the server restart without waiting. It reads what is open first and asks,
/// counting the conversations, replies and scheduler runs it interrupts; then every service restarts at once.
struct ServerRestartNowButton: View {
    let restarter: ServerRestarter
    @State private var open: OpenWork?
    @State private var reading = false

    var body: some View {
        Button(reading ? "Checking…" : "Restart Now", role: .destructive) {
            reading = true
            Task {
                open = await restarter.openWork()
                reading = false
            }
        }
        .foregroundStyle(Color.warning)
        .disabled(restarter.phase == .running || reading)
        .confirmationDialog("Restart all SHAFT services now?", isPresented: Binding(
            get: { open != nil }, set: { if !$0 { open = nil } }
        ), titleVisibility: .visible, presenting: open) { _ in
            Button("Restart Now", role: .destructive) { restarter.start(force: true) }
        } message: { open in
            Text(open.summary)
        }
    }
}

struct ServerRestartFeedback: View {
    let restarter: ServerRestarter
    var showSuccess = false

    var body: some View {
        switch restarter.phase {
        case .running:
            HStack(spacing: Design.Space.s8) {
                ProgressView().controlSize(.small)
                Text("Restarting the server…").foregroundStyle(Color.textSecondary)
            }
        case .failed(let message):
            Text(message).foregroundStyle(Color.warning).textSelection(.enabled)
        case .done where showSuccess:
            Text("Server restarted.").foregroundStyle(Color.textSecondary)
        default:
            EmptyView()
        }
    }
}

struct ServiceSettingsControls: ViewModifier {
    let store: ServicesStore?
    @Binding var confirming: String?
    #if os(macOS)
    @Environment(\.serverUpdater) private var updater
    #endif

    func body(content: Content) -> some View {
        content
            .task(id: store.map(ObjectIdentifier.init)) { await store?.load() }
            #if os(macOS)
            .task(id: store.map(ObjectIdentifier.init)) {
                if store != nil { updater?.checkForUpdate() }     // a local `shaft deploy --check`: not while a deploy runs
            }
            #endif
            .confirmationDialog(confirmation, isPresented: Binding(
                get: { confirming != nil }, set: { if !$0 { confirming = nil } }
            ), titleVisibility: .visible) {
                if let name = confirming, let store {
                    Button("Restart") {
                        confirming = nil
                        Task { await store.restart(name) }
                    }
                }
            }
    }

    private var confirmation: String {
        confirming == "api" ? "Restart the API? Running replies would be cut, so it refuses while one runs." :
            "Restart the scheduler once its runs end? It starts nothing new until then, and cuts nothing."
    }
}

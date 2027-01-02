import Observation
import SHAFTKit
import SwiftUI

/// Loads paired Macs granting this instance command access and coordinates History and Turn Off sheets.
@MainActor
@Observable
final class InstanceMacsStore {
    private(set) var macs: [RemoteMac]?
    private(set) var unsupported = false
    private(set) var loadError: String?
    private(set) var actionError: String?
    private(set) var busy = false
    var historyTarget: RemoteMac?
    var confirmingTurnOff: RemoteMac?

    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private var instance = ""
    @ObservationIgnored private var loadGeneration = 0

    func grantingMacs() -> [RemoteMac] {
        (macs ?? []).filter { $0.grants[instance] != nil }
    }

    func modeText(for mac: RemoteMac) -> LocalizedStringKey? {
        switch mac.mode(of: instance) {
        case .ask: "Ask me each time"
        case .free: "Run freely"
        case nil: nil
        }
    }

    func rawMode(for mac: RemoteMac) -> String? {
        mac.grants[instance]
    }

    func load(client: APIClient, instance: String) async {
        let sameTarget = self.client === client && self.instance == instance
        self.client = client
        self.instance = instance
        if !sameTarget {
            macs = nil
            unsupported = false
            loadError = nil
            actionError = nil
            historyTarget = nil
            confirmingTurnOff = nil
        }
        await reload()
    }

    func reload() async {
        guard let client, !busy else { return }
        loadGeneration += 1
        let generation = loadGeneration
        do {
            let loaded = try await client.remoteMacs()
            guard generation == loadGeneration, !Task.isCancelled else { return }
            macs = loaded
            unsupported = false
            loadError = nil
        } catch {
            guard generation == loadGeneration, !Task.isCancelled, let failure = APIError.from(error) else { return }
            unsupported = failure.status == 404
            loadError = unsupported ? nil : failure.message
            if unsupported { macs = nil }
        }
    }

    func turnOff(_ mac: RemoteMac) async {
        guard let client, !busy else { return }
        busy = true
        actionError = nil
        loadGeneration += 1     // a list read before this must not bring the Mac back
        do {
            try await client.turnOffRemoteMac(id: mac.id)
            if self.client === client {
                macs?.removeAll { $0.id == mac.id }
                if historyTarget?.id == mac.id { historyTarget = nil }
            }
        } catch {
            if self.client === client, let failure = APIError.from(error) { actionError = failure.message }
        }
        busy = false
        await reload()          // also what another instance's screen asked for meanwhile
    }
}

/// Attaches the remote-Macs load task, History sheet, and Turn Off confirmation outside the Form sections.
struct InstanceMacsControls: ViewModifier {
    private struct Target: Equatable {
        let clientID: ObjectIdentifier
        let instance: String
    }

    let client: APIClient
    let instance: String
    @State private var store = InstanceMacsStore()

    func body(content: Content) -> some View {
        @Bindable var store = store
        content
            .environment(store)
            .task(id: Target(clientID: ObjectIdentifier(client), instance: instance)) {
                await store.load(client: client, instance: instance)
            }
            .sheet(item: $store.historyTarget) { mac in
                RemoteMacHistorySheet(client: client, mac: mac)
            }
            .confirmationDialog(
                turnOffTitle,
                isPresented: Binding(
                    get: { store.confirmingTurnOff != nil },
                    set: { if !$0 { store.confirmingTurnOff = nil } }
                ),
                titleVisibility: .visible,
                presenting: store.confirmingTurnOff
            ) { mac in
                Button("Turn Off", role: .destructive) {
                    Task { await store.turnOff(mac) }
                }
            } message: { mac in
                Text("""
                    This turns off commands on \(mac.name) for every instance and ends any running commands there. \
                    Only SHAFT on \(mac.name) can turn it back on.
                    """)
            }
    }

    private var turnOffTitle: LocalizedStringKey {
        if let mac = store.confirmingTurnOff {
            return "Turn off commands on \(mac.name)?"
        }
        return "Turn off commands?"
    }
}

/// In an instance's Settings → Access (iOS and macOS): paired Macs that allow this instance to run commands.
struct InstanceMacsSection: View {
    @Environment(InstanceMacsStore.self) private var store: InstanceMacsStore?

    var body: some View {
        if let store, !store.unsupported {
            let granted = store.grantingMacs()
            if !granted.isEmpty || store.loadError != nil {
                Section {
                    LoadWarnings(store.loadError) { await store.reload() }
                    ForEach(granted) { mac in
                        RemoteMacRow(store: store, mac: mac)
                    }
                    if let error = store.actionError {
                        Text(verbatim: error)
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                    }
                } header: {
                    Text("Other Macs")
                } footer: {
                    Text("To allow commands or widen access, open SHAFT on that Mac and go to Settings → Commands.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
        }
    }
}

private struct RemoteMacRow: View {
    let store: InstanceMacsStore
    let mac: RemoteMac

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(verbatim: mac.name)
                .font(.body.weight(.medium))
                .foregroundStyle(Color.textPrimary)
            Group {
                if let mode = store.modeText(for: mac) {
                    Text(mode)
                } else if let raw = store.rawMode(for: mac) {
                    Text(verbatim: raw)
                }
                Text(mac.live ? "Connected" : "Not connected")
            }
            .foregroundStyle(Color.textSecondary)
            HStack(spacing: Design.Space.s16) {
                Button("History") { store.historyTarget = mac }
                    .foregroundStyle(Color.brand)
                Button("Turn Off", role: .destructive) { store.confirmingTurnOff = mac }
                    .foregroundStyle(Color.danger)
            }
        }
        .buttonStyle(.borderless)
        .disabled(store.busy)
    }
}

private struct RemoteMacHistorySheet: View {
    let client: APIClient
    let mac: RemoteMac
    @Environment(\.dismiss) private var dismiss
    @State private var runs: [RemoteMacRun]?
    @State private var read = ReadState()

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LoadWarnings(read.failure) { await load() }
                    if read.isEmpty(hasRows: runs?.isEmpty == false) {
                        Text("No runs yet.").foregroundStyle(Color.textSecondary)
                    } else if read.isPending(hasRows: runs?.isEmpty == false) {
                        LoadPending("Loading history…")
                    }
                    if let runs {
                        ForEach(runs) { run in
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                SSHVerbatim(run.what)
                                    .foregroundStyle(Color.textPrimary)
                                Text(verbatim: run.instance)
                                if let date = SHAFTJSON.parseStamp(run.ts) {
                                    Text(date.formatted(date: .abbreviated, time: .shortened))
                                } else {
                                    Text(verbatim: run.ts)
                                }
                                stateText(run.state)
                                howText(run.how)
                                if let exit = run.exit { Text("Exit code \(exit)") }
                                if let seconds = run.seconds {
                                    Text("\(seconds.formatted(.number.precision(.fractionLength(0...2)))) seconds")
                                }
                            }
                            .foregroundStyle(Color.textSecondary)
                        }
                    }
                } header: {
                    Text(verbatim: mac.name)
                }
                .listRowBackground(Color.elevated)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            #if os(macOS)
            .frame(minWidth: 460, idealWidth: 520, minHeight: 340, idealHeight: 420)
            #else
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .uxScreen("settings.instance.mac.history")
            .navigationTitle("Command History")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
            .task(id: mac.id) { await load() }
        }
    }

    private func load() async {
        do {
            let answer = try await client.remoteMacLog(id: mac.id)
            guard !Task.isCancelled else { return }
            runs = answer
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
        }
    }

    @ViewBuilder
    private func stateText(_ state: String) -> some View {
        switch state {
        case "running": Text("Running")
        case "done": Text("Completed")
        case "failed": Text("Did not run")
        case "unknown": Text("Stopped, or may have run")
        default: Text(verbatim: state)
        }
    }

    @ViewBuilder
    private func howText(_ how: String) -> some View {
        switch how {
        case "approved": Text("You approved it")
        case "free": Text("Ran freely")
        default: Text(verbatim: how)
        }
    }
}

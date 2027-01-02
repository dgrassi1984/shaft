import LocalAuthentication
import SHAFTKit
import SwiftUI

/// Reusable form controls for allowing remote commands on this Mac, shared by Settings and the pairing offer sheet.
struct MacCommandsForm: View {
    let host: MacCommandHost
    let store: InstancesStore

    /// Keeps the switch visually on after the operator flips it until at least one instance is chosen.
    @State private var turningOn = false
    @State private var busy = false
    @State private var error: String?
    @State private var confirmingFree: String?

    private var switchOn: Bool { host.isOn || turningOn }

    private var instanceNames: [String] {
        var names = Set(store.instances.map(\.name))
        names.formUnion(store.paused.map(\.name))
        names.formUnion(host.grants.keys)
        return names.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    }

    var body: some View {
        Section {
            switch host.availability {
            case .serverIsHere:
                Text("SHAFT runs on this Mac, so instances never get a shell here.")
                    .foregroundStyle(Color.textSecondary)
            case .oldServer:
                Text("Update SHAFT on its Mac first.")
                    .foregroundStyle(Color.textSecondary)
            case .checking:
                HStack(spacing: Design.Space.s8) {
                    ProgressView().controlSize(.small)
                    Text("Checking server…").foregroundStyle(Color.textSecondary)
                }
            case .unpaired:
                Text("Pair this Mac with a SHAFT server first.")
                    .foregroundStyle(Color.textSecondary)
            case .available:
                availableRows
            }
            if let problem = host.problem {
                Text(verbatim: problem)
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
            if let error {
                Text(verbatim: error)
                    .font(.footnote)
                    .foregroundStyle(Color.danger)
            }
        } footer: {
            if host.availability == .available {
                Text("""
                    Commands run with your user's permissions. It works only while this Mac is on and SHAFT is open. \
                    Only this Mac can turn it on.
                    """)
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .listRowBackground(Color.elevated)
    }

    @ViewBuilder
    private var availableRows: some View {
        // Attach tasks, observers, and the confirmation dialog to this single row, never the Section, so SwiftUI
        // Form does not duplicate them per row.
        HStack {
            Toggle("Allow commands on this Mac", isOn: Binding(
                get: { switchOn },
                set: { on in toggleSwitch(on) }
            ))
            .toggleStyle(.switch)
            .disabled(busy)
            if busy { ProgressView().controlSize(.small) }
        }
        .task(id: ObjectIdentifier(store)) {
            if !store.loaded { await store.refresh() }
        }
        .onChange(of: host.isOn) { _, isOn in
            if !isOn { turningOn = false }
        }
        .confirmationDialog(
            "Run commands freely?",
            isPresented: Binding(get: { confirmingFree != nil }, set: { if !$0 { confirmingFree = nil } }),
            titleVisibility: .visible,
            presenting: confirmingFree
        ) { instance in
            Button("Run Freely", role: .destructive) {
                apply(instance: instance, mode: .free)
            }
        } message: { instance in
            Text("""
                \(instance) can do anything you can do on this Mac, including deleting files and in its own \
                autonomous work, without asking.
                """)
        }
        if host.isOn {
            if !host.macName.isEmpty {
                LabeledContent("Name") { Text(verbatim: host.macName) }
            }
            LabeledContent("Connection", value: connectionLabel)
        }
        if switchOn {
            let names = instanceNames
            if names.isEmpty {
                if !store.loaded && store.error == nil {
                    HStack(spacing: Design.Space.s8) {
                        ProgressView().controlSize(.small)
                        Text("Loading instances…").foregroundStyle(Color.textSecondary)
                    }
                } else {
                    Text("No instances yet.").foregroundStyle(Color.textSecondary)
                }
            } else {
                ForEach(names, id: \.self) { name in
                    Picker(selection: modeBinding(for: name)) {
                        Text("Off").tag(MacCommandMode?.none)
                        Text("Ask me each time").tag(Optional(MacCommandMode.ask))
                        Text("Run freely").tag(Optional(MacCommandMode.free))
                    } label: {
                        Text(verbatim: name)
                    }
                    .pickerStyle(.menu)
                    .disabled(busy)
                }
            }
            if !host.isOn && host.grants.isEmpty {
                Text("Choose an instance.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
        }
    }

    private var connectionLabel: String {
        if host.isConnected { return String(localized: "Connected") }
        return host.problem == nil ? String(localized: "Connecting…") : String(localized: "Not connected")
    }

    private func toggleSwitch(_ on: Bool) {
        guard !busy else { return }
        error = nil
        if on {
            if !host.isOn { turningOn = true }
            return
        }
        turningOn = false
        guard host.isOn else { return }
        busy = true
        Task {
            defer { busy = false }
            await host.turnOff()
        }
    }

    private func modeBinding(for instance: String) -> Binding<MacCommandMode?> {
        Binding(
            get: { host.grants[instance] },
            set: { next in
                guard !busy, next != host.grants[instance] else { return }
                if next == .free {
                    confirmingFree = instance
                } else {
                    apply(instance: instance, mode: next)
                }
            }
        )
    }

    private func apply(instance: String, mode: MacCommandMode?) {
        guard !busy else { return }
        var updated = host.grants
        updated[instance] = mode
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                if !host.isOn {
                    guard !updated.isEmpty else { return }
                    try await host.turnOn(updated)
                    turningOn = false
                } else {
                    try await host.set(updated)
                }
            } catch {
                if !Self.isCancelledAuthentication(error) {
                    self.error = APIError.from(error)?.message ?? error.localizedDescription
                }
            }
        }
    }

    /// Touch ID / login password cancellation returns quietly to the previous choice instead of showing an error.
    private static func isCancelledAuthentication(_ error: any Error) -> Bool {
        if APIError.isCancellation(error) { return true }
        if let la = error as? LAError, [.userCancel, .appCancel, .systemCancel].contains(la.code) { return true }
        if let cocoa = error as? CocoaError, cocoa.code == .userCancelled { return true }
        return false
    }
}

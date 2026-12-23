import SHAFTKit
import SwiftUI

struct InstanceUrgentAlertsSection: View {
    let store: InstanceUrgentAlertsStore
    @Binding var confirmingCancel: UrgentAlert?

    var body: some View {
        Section {
            if let error = store.loadError {
                Text(error)
                    .foregroundStyle(store.unsupported ? Color.textSecondary : Color.warning)
                if !store.unsupported {
                    Button("Try again") { Task { await store.load() } }
                        .foregroundStyle(Color.brand)
                        .disabled(store.busy)
                }
            }
            if let alerts = store.alerts {
                if let note = store.deviceNote {
                    Label(note, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
                if alerts.isEmpty {
                    Text("No urgent alerts in force. Ask \(store.instance) in chat to tell you at once when something happens.")
                        .foregroundStyle(Color.textSecondary)
                } else {
                    ForEach(alerts) { alert in
                        activeRow(alert)
                    }
                }
            } else if store.loadError == nil {
                ProgressView("Loading urgent alerts…")
            }
            if let error = store.unlistedCancelError {
                Text("Couldn't cancel \(error.id): \(error.message)")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        } header: {
            Text("In force")
        } footer: {
            introText
        }
        .listRowBackground(Color.elevated)

        if store.alerts != nil, !store.ended.isEmpty {
            Section("Ended recently") {
                ForEach(store.ended) { alert in
                    endedRow(alert)
                }
            }
            .listRowBackground(Color.elevated)
        }
    }

    private var introText: some View {
        Text("Urgent alerts can pass a Focus as Time Sensitive notifications and wake \(store.instance) at once when matching mail or messages arrive. \(store.instance) arms one only when you ask in chat to be told at once.")
            .foregroundStyle(Color.textSecondary)
    }

    private func activeRow(_ alert: UrgentAlert) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(verbatim: alert.event)
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            if let watching = store.watchingLine(for: alert) {
                Text(verbatim: watching)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if let asked = store.askedLine(for: alert) {
                Text(verbatim: asked)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            Text(verbatim: store.activeMetadata(for: alert))
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: Design.Space.s12) {
                Button("Cancel", role: .destructive) { confirmingCancel = alert }
                    .disabled(store.busy)
                    .accessibilityLabel(InstanceUrgentAlertsStore.cancelAccessibilityLabel(for: alert))
                if store.cancelling == alert.id {
                    ProgressView().controlSize(.small)
                }
            }
            .buttonStyle(.borderless)
            .padding(.top, Design.Space.s4)
            if let error = store.cancelError, error.id == alert.id {
                Text(error.message)
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        }
    }

    private func endedRow(_ alert: UrgentAlert) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(verbatim: alert.event)
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            if let watching = store.watchingLine(for: alert) {
                Text(verbatim: watching)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if let asked = store.askedLine(for: alert) {
                Text(verbatim: asked)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            Text(verbatim: store.endedMetadata(for: alert))
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// Cancel confirmation owned outside any `Section` inside a `Form`.
struct InstanceUrgentAlertsControls: ViewModifier {
    let store: InstanceUrgentAlertsStore?
    @Binding var confirmingCancel: UrgentAlert?

    func body(content: Content) -> some View {
        content
            .confirmationDialog(
                confirmingCancel.map { "Cancel urgent alert \($0.id)?" } ?? "",
                isPresented: Binding(
                    get: { confirmingCancel != nil },
                    set: { if !$0 { confirmingCancel = nil } }
                ),
                titleVisibility: .visible,
                presenting: confirmingCancel
            ) { alert in
                Button("Cancel alert", role: .destructive) {
                    confirmingCancel = nil
                    guard let store else { return }
                    Task { await store.cancel(id: alert.id) }
                }
                Button("Keep", role: .cancel) { confirmingCancel = nil }
            } message: { alert in
                Text(verbatim: alert.event)
            }
    }
}

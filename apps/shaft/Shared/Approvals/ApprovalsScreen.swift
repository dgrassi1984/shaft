import SHAFTKit
import SwiftUI

/// Approvals (docs/app-api.md): what the instances want to do that other people would hear about, waiting for the
/// operator's Approve or Decline, then the recent decisions. Opened from the sidebar, the strip in the instance's chat
/// and the approval's notification.
struct ApprovalsScreen: View {
    let client: APIClient
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var store: ApprovalsStore?
    @State private var focus: String?

    var body: some View {
        Group {
            if let store {
                approvalsList(store)
            } else {
                LoadPending("Loading approvals…")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .uxScreen("approvals")
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Approvals"))
        .pageActions(title: String(localized: "Approvals")) { EmptyView() }
        #else
        .navigationTitle("Approvals")
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task(id: ObjectIdentifier(client)) {
            store = ApprovalsStore(client: client)
        }
        // Keep the loaded store while another tab shows.
        .task(id: pageChrome == .hidden ? nil : store.map(ObjectIdentifier.init)) {
            guard pageChrome != .hidden, let store else { return }
            while !Task.isCancelled {
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func approvalsList(_ store: ApprovalsStore) -> some View {
        // macOS List rows inserted after loading can stay at their estimated height. Not a LazyVStack either: a card
        // that moved from the pending ones to Recent kept its buttons and spinner there after it was approved.
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s12) {
                    let hasRows = !store.approvals.isEmpty
                    if let failure = store.listRead.failure {
                        LoadWarnings(failure) { await store.refresh() }
                    }
                    if let error = store.actionError, error != store.listRead.failure {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if store.listRead.isPending(hasRows: hasRows) {
                        LoadPending("Loading approvals…")
                    } else if store.listRead.isUpdating(hasRows: hasRows) {
                        LoadUpdating()
                    } else if store.listRead.isEmpty(hasRows: hasRows) {
                        ContentUnavailableView("No Approvals", systemImage: "checkmark.seal",
                                               description: Text("Calendar changes that need your approval appear here."))
                            .frame(maxWidth: .infinity)
                    }
                    ForEach(store.pending) { card($0, store: store) }
                    if !store.recent.isEmpty {
                        Text("Recent")
                            .font(.headline)
                            .accessibilityAddTraits(.isHeader)
                        ForEach(store.recent) { card($0, store: store) }
                    }
                }
                .frame(maxWidth: 680, alignment: .leading)
                .padding(Design.Space.gutter)
                .frame(maxWidth: .infinity)
            }
            .refreshable {
                UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
                await store.refresh()
            }
            .onChange(of: model.openApproval, initial: true) { _, target in
                guard let target else { return }
                if focus == target, store.approvals.contains(where: { $0.id == target }) {
                    proxy.scrollTo(target, anchor: .center)
                }
                focus = target
                model.openApproval = nil
            }
            .onChange(of: focus.flatMap { id in store.approvals.contains { $0.id == id } ? id : nil },
                      initial: true) { _, target in
                if let target { proxy.scrollTo(target, anchor: .center) }
            }
        }
    }

    private func card(_ approval: Approval, store: ApprovalsStore) -> some View {
        ApprovalCard(approval: approval, working: store.working.contains(approval.id), focused: approval.id == focus) {
            decision in
            Task {
                await store.act(approval, decision)
                await instances.refresh()
            }
        }
        .id(approval.id)
    }
}

private struct ApprovalCard: View {
    let approval: Approval
    let working: Bool
    let focused: Bool
    let act: (Approval.Decision) -> Void
    @State private var confirmingOverreach = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(verbatim: approval.headline)
                .font(.title3.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            Text(verbatim: approval.title).font(.headline)
            if let wasWhen = approval.wasWhen {
                Text(verbatim: wasWhen).strikethrough().foregroundStyle(Color.textSecondary)
            }
            if !approval.when.isEmpty { Text(verbatim: approval.when) }
            ForEach(approval.changes.indices, id: \.self) { index in
                Text(verbatim: approval.changes[index])
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !approval.notified.isEmpty, approval.state == .pending || approval.state == .approved {
                let people = approval.notified.joined(separator: ", ")
                Text(approval.state == .pending ? "Google will notify \(people)" : "Google notified \(people)")
            }
            ForEach(approval.warnings.indices, id: \.self) { index in
                Label {
                    Text(verbatim: approval.warnings[index])
                } icon: {
                    Image(systemName: "exclamationmark.triangle")
                }
                .foregroundStyle(Color.warning)
            }
            Text(verbatim: facts)
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
            if approval.state == .pending {
                controls
            } else {
                Text(verbatim: decided)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(approval.state == .failed ? Color.warning : Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .lineLimit(nil)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s12)
        .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.card))
        .overlay {
            if focused {
                RoundedRectangle(cornerRadius: Design.Radius.card)
                    .strokeBorder(Color.brand, lineWidth: 2)
                    .allowsHitTesting(false)
            }
        }
    }

    /// Whose request it is, the calendar it changes and, while it waits, until when it can be approved.
    private var facts: String {
        var parts = [approval.instance, approval.calendar]
        if approval.state == .pending {
            parts.append("Expires \(approval.expiresAt.formatted(date: .abbreviated, time: .shortened))")
        }
        return parts.joined(separator: " · ")
    }

    private var decided: String {
        let state = approval.state.rawValue.capitalized
        guard !approval.result.isEmpty else { return state }
        return approval.state == .failed ? "\(state): \(approval.result)" : approval.result
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack {
                Button("Approve") { act(.approve) }.buttonStyle(.borderedProminent)
                Button("Decline") { act(.decline) }.buttonStyle(.bordered)
                if approval.canOverreach {
                    Menu {
                        Button("Reject as over-reach…", role: .destructive) { confirmingOverreach = true }
                    } label: {
                        Label("More approval options", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                    }
                    .menuIndicator(.hidden)
                    .fixedSize()
                }
                if working { ProgressView().controlSize(.small).accessibilityLabel("Submitting decision") }
            }
            .disabled(working)
        }
        .confirmationDialog("Reject as over-reach?", isPresented: $confirmingOverreach, titleVisibility: .visible) {
            Button("Reject as over-reach", role: .destructive) { act(.overreach) }
        } message: {
            Text("This also stops \(approval.instance) from proposing this kind of action until you allow it again.")
        }
    }
}

struct ApprovalsRow: View {
    let pending: Int
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Approvals", systemImage: "checkmark.seal")
                Spacer()
                if pending > 0 {
                    Text("\(pending)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.danger))
                        .accessibilityLabel("\(pending) pending")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

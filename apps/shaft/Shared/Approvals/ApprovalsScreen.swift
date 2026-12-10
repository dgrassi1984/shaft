import SHAFTKit
import SwiftUI

struct ApprovalsScreen: View {
    let client: APIClient
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    @State private var store: ApprovalsStore?
    @State private var focus: String?

    var body: some View {
        Group {
            if let store {
                approvalsList(store)
            } else {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        .navigationTitle("Approvals")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task(id: ObjectIdentifier(client)) {
            let store = ApprovalsStore(client: client)
            self.store = store
            while !Task.isCancelled {
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func approvalsList(_ store: ApprovalsStore) -> some View {
        // macOS List rows inserted after loading can stay at their estimated height.
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Design.Space.s12) {
                    if let error = store.actionError ?? store.refreshError {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if !store.loaded && store.refreshError == nil {
                        ProgressView().frame(maxWidth: .infinity)
                    } else if store.loaded && store.approvals.isEmpty {
                        ContentUnavailableView("No Approvals", systemImage: "checkmark.seal",
                                               description: Text("Calendar changes that need your approval appear here."))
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
            .refreshable { await store.refresh() }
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
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                ForEach(approval.changes.indices, id: \.self) { index in
                    Text(verbatim: approval.changes[index]).fixedSize(horizontal: false, vertical: true)
                }
            }
            .textSelection(.enabled)
            if !approval.notified.isEmpty {
                Text("Google will notify \(approval.notified.joined(separator: ", "))")
            }
            LabeledContent("Calendar", value: approval.calendar)
            LabeledContent("Instance", value: approval.instance)
            LabeledContent("Expires", value: approval.expiresAt.formatted(date: .abbreviated, time: .shortened))
            ForEach(approval.warnings.indices, id: \.self) { index in
                Label {
                    Text(verbatim: approval.warnings[index])
                } icon: {
                    Image(systemName: "exclamationmark.triangle")
                }
                .foregroundStyle(Color.warning)
            }
            if approval.state == .pending {
                controls
            } else {
                Text(approval.state.rawValue.capitalized)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(approval.state == .failed ? Color.warning : Color.textSecondary)
                if !approval.result.isEmpty {
                    Text(verbatim: approval.result).fixedSize(horizontal: false, vertical: true)
                }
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

    private var controls: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack {
                Button("Approve") { act(.approve) }.buttonStyle(.borderedProminent)
                Button("Decline") { act(.decline) }.buttonStyle(.bordered)
                if approval.canOverreach {
                    Menu {
                        Button("Reject as over-reach", role: .destructive) { act(.overreach) }
                    } label: {
                        Label("More approval options", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                    }
                }
                if working { ProgressView().controlSize(.small).accessibilityLabel("Submitting decision") }
            }
            .disabled(working)
            if approval.canOverreach {
                Text("Rejecting as over-reach stops this instance from proposing this kind of action.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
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

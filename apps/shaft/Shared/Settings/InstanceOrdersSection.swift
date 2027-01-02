import SHAFTKit
import SwiftUI

struct InstanceOrdersSection: View {
    let store: InstanceOrdersStore
    @Binding var confirmingDrop: StandingOrder?
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @State private var cancelled = false

    private var canAdd: Bool {
        !finishing && !store.busy && store.orders != nil && !store.isDraftTooLong
            && (dictation.hasPendingAudio || store.canAdd)
    }

    var body: some View {
        if store.orders != nil {
            Section {
                HStack(alignment: .bottom, spacing: Design.Space.s4) {
                    TextField("New standing order", text: draftBinding,
                              prompt: Text("Write a decision that stays in force until dropped"),
                              axis: .vertical)
                        .lineLimit(3...8)
                        .labelsHidden()
                        .accessibilityLabel("New standing order")
                    DictateButton(dictation, text: draftBinding, instance: store.instance)
                }
                .disabled(store.busy || finishing)
                .onDisappear {
                    cancelled = true
                    dictation.stopNow()
                }
                if store.isDraftTooLong {
                    Text("\(store.draftLength) of \(store.maxText) characters")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
                HStack(spacing: Design.Space.s12) {
                    Button("Add", action: add)
                        .foregroundStyle(Color.brand)
                        .disabled(!canAdd)
                    if store.adding {
                        ProgressView().controlSize(.small)
                    }
                }
                .buttonStyle(.borderless)
                if let error = store.addError {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
                if store.dropped.isEmpty, let error = store.unlistedRestoreError {
                    Text("Couldn't restore \(error.id): \(error.message)")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
            } header: {
                Text("Add")
            } footer: {
                introText
            }
            .listRowBackground(Color.elevated)
        }

        Section {
            if store.unsupported, let error = store.loadError {
                Text(error).foregroundStyle(Color.textSecondary)
            } else {
                LoadWarnings(store.loadError) { await store.load() }
                    .disabled(store.busy)
            }
            if let orders = store.orders {
                if orders.isEmpty && store.loadError == nil {
                    Text("No standing orders in force.")
                        .foregroundStyle(Color.textSecondary)
                } else {
                    ForEach(orders) { order in
                        activeRow(order)
                    }
                }
            } else if store.loadError == nil {
                LoadPending("Loading standing orders…")
            }
            if let error = store.unlistedDropError {
                Text("Couldn't drop \(error.id): \(error.message)")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        } header: {
            Text("In force")
        } footer: {
            if store.orders == nil {
                introText
            }
        }
        .listRowBackground(Color.elevated)

        if store.orders != nil, !store.dropped.isEmpty {
            Section("Dropped recently") {
                ForEach(store.dropped) { order in
                    droppedRow(order)
                }
                if let error = store.unlistedRestoreError {
                    Text("Couldn't restore \(error.id): \(error.message)")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
            }
            .listRowBackground(Color.elevated)
        }
    }

    private func add() {
        guard canAdd else { return }
        cancelled = false
        finishing = true
        Task {
            defer { finishing = false }
            guard await dictation.finishForSend(timeout: .seconds(4)), !cancelled, store.canAdd else { return }
            await store.add()
        }
    }

    private var introText: some View {
        Text("These are decisions that stay in force until dropped; \(store.instance) sees each one every time it runs, and you can also ask it in chat to drop one.")
            .foregroundStyle(Color.textSecondary)
    }

    private var draftBinding: Binding<String> {
        Binding(
            get: { store.draft },
            set: {
                store.draft = $0
                store.draftDidChange()
            }
        )
    }

    private func activeRow(_ order: StandingOrder) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(verbatim: order.text)
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Text(verbatim: store.activeMetadata(for: order))
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: Design.Space.s12) {
                Button("Drop", role: .destructive) { confirmingDrop = order }
                    .disabled(store.busy)
                    .accessibilityLabel(InstanceOrdersStore.dropAccessibilityLabel(for: order))
                if store.dropping == order.id {
                    ProgressView().controlSize(.small)
                }
            }
            .buttonStyle(.borderless)
            .padding(.top, Design.Space.s4)
            if let error = store.dropError, error.id == order.id {
                Text(error.message)
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        }
    }

    private func droppedRow(_ order: StandingOrder) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(verbatim: order.text)
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Text(verbatim: store.droppedMetadata(for: order))
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: Design.Space.s12) {
                Button("Restore") { Task { await store.restore(order) } }
                    .foregroundStyle(Color.brand)
                    .disabled(store.busy)
                    .accessibilityLabel(InstanceOrdersStore.restoreAccessibilityLabel(for: order))
                if store.restoring == order.id {
                    ProgressView().controlSize(.small)
                }
            }
            .buttonStyle(.borderless)
            .padding(.top, Design.Space.s4)
            if let error = store.restoreError, error.id == order.id {
                Text(error.message)
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        }
    }
}

/// Drop confirmation owned outside any `Section` inside a `Form`.
struct InstanceOrdersControls: ViewModifier {
    let store: InstanceOrdersStore?
    @Binding var confirmingDrop: StandingOrder?

    func body(content: Content) -> some View {
        content
            .confirmationDialog(
                confirmingDrop.map { "Drop order \($0.id)?" } ?? "",
                isPresented: Binding(
                    get: { confirmingDrop != nil },
                    set: { if !$0 { confirmingDrop = nil } }
                ),
                titleVisibility: .visible,
                presenting: confirmingDrop
            ) { order in
                Button("Drop", role: .destructive) {
                    confirmingDrop = nil
                    guard let store else { return }
                    Task { await store.drop(id: order.id) }
                }
            } message: { order in
                Text(verbatim: order.text)
            }
    }
}

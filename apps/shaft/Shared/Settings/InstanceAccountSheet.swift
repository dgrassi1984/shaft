#if os(macOS)
import AppKit
#else
import UIKit
import UniformTypeIdentifiers
#endif
import SHAFTKit
import SwiftUI

struct InstanceAccountSheet: View {
    let store: InstanceKeysStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @State private var form: InstanceAccountForm
    @State private var copied = false
    @State private var confirmingDelete = false
    @State private var copyFeedbackTask: Task<Void, Never>?

    init(store: InstanceKeysStore, key: InstanceKey) {
        self.store = store
        _form = State(initialValue: InstanceAccountForm(key: key))
    }

    var body: some View {
        @Bindable var form = form
        let busy = store.saving || store.deleting != nil
        NavigationStack {
            Form {
                Section {
                    if !form.hosts.isEmpty {
                        LabeledContent("Site") {
                            Text(form.hosts.joined(separator: ", "))
                                .textSelection(.enabled)
                        }
                    }
                    if !form.currentUsername.isEmpty {
                        LabeledContent("User name") {
                            Text(form.currentUsername)
                                .textSelection(.enabled)
                        }
                    }
                    LabeledContent("State") {
                        Text(InstanceAccountForm.statusLine(for: form.state))
                            .foregroundStyle(Color.textSecondary)
                    }
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        LabeledContent("Password") {
                            if let password = form.revealedPassword {
                                Text(verbatim: password)
                                    .font(.body.monospaced())
                                    .textSelection(.enabled)
                            } else {
                                Text(verbatim: "••••••••••••")
                                    .font(.body.monospaced())
                                    .foregroundStyle(Color.textSecondary)
                                    .accessibilityLabel("Hidden")
                            }
                        }
                        HStack(spacing: Design.Space.s16) {
                            if form.revealedPassword != nil {
                                Button("Hide") { form.hide() }
                                    .foregroundStyle(Color.brand)
                                    .accessibilityLabel("Hide password")
                            } else {
                                Button("Show") {
                                    Task { await form.reveal(from: store) }
                                }
                                .foregroundStyle(Color.brand)
                                .accessibilityLabel("Show password")
                                .disabled(form.revealing || busy)
                            }
                            Button(copied ? LocalizedStringKey("Copied") : LocalizedStringKey("Copy")) {
                                copyPassword()
                            }
                            .foregroundStyle(Color.brand)
                            .accessibilityLabel("Copy password")
                            .disabled(form.revealing || busy)
                            if form.revealing {
                                ProgressView().controlSize(.small)
                            }
                        }
                        .buttonStyle(.borderless)
                        if let error = form.revealError {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.warning)
                        }
                    }
                }
                .listRowBackground(Color.elevated)

                Section {
                    labelled("User name") {
                        TextField("User name", text: $form.username,
                                  prompt: Text(form.currentUsername.isEmpty ? "User name" : form.currentUsername))
                            .textContentType(.username)
                            .autocorrectionDisabled()
                            #if os(iOS)
                            .textInputAutocapitalization(.never)
                            #endif
                            .disabled(busy)
                    }
                    labelled("New password") {
                        SecureField("New password", text: $form.newPassword, prompt: Text("Unchanged"))
                            // .newPassword opens iOS's strong password panel, and each key typed beside it replaces the last one.
                            .textContentType(.password)
                            .disabled(busy)
                    }
                    if let error = form.saveError {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                    }
                } header: {
                    Text("Change")
                } footer: {
                    Text("This changes what SHAFT keeps, not the password on the site: change it there first. "
                         + "A blank field keeps its current value. "
                         + "\(store.instance) never sees the password.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)

                Section {
                    Button("Delete Account…", role: .destructive) { confirmingDelete = true }
                        .accessibilityLabel("Delete \(form.name)")
                        .disabled(busy || form.revealing)
                    if let deleteError = store.deleteError {
                        Text(deleteError)
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                    }
                } footer: {
                    Text("Removes this saved login from SHAFT. The account on the site stays.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("settings.instance.account")
            .navigationTitle(form.name)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(form.hasUnsavedInput ? LocalizedStringKey("Cancel") : LocalizedStringKey("Done")) {
                        form.cancel()
                        store.clearDeleteError()
                        dismiss()
                    }
                    .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save() }
                        .disabled(!form.canSave(saving: busy))
                }
            }
        }
        .interactiveDismissDisabled(busy)
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { form.hide() }
        }
        #if os(macOS)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in
            form.hide()
        }
        #endif
        .onDisappear {
            copyFeedbackTask?.cancel()
            form.clearSecret()
        }
        .confirmationDialog("Delete “\(form.name)”?", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("Delete", role: .destructive) {
                Task {
                    if await store.delete(name: form.name) {
                        form.clearSecret()
                        dismiss()
                    }
                }
            }
        } message: {
            Text("This removes the saved login from SHAFT. \(store.instance) will no longer be able to sign in with it. The account on the site stays.")
        }
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 520, minHeight: 400, idealHeight: 500)
        #endif
        .staysThroughQuit()
    }

    @ViewBuilder
    private func labelled<Field: View>(_ title: LocalizedStringKey, @ViewBuilder _ field: () -> Field) -> some View {
        #if os(iOS)
        LabeledContent(title) { field().multilineTextAlignment(.trailing) }
        #else
        field()
        #endif
    }

    private func save() {
        Task {
            if await form.submit(to: store) {
                dismiss()
            }
        }
    }

    private func copyPassword() {
        Task {
            let ok = await form.copyPassword(from: store) { password in
                Self.copyToPasteboard(password)
            }
            guard ok else { return }
            copied = true
            copyFeedbackTask?.cancel()
            copyFeedbackTask = Task {
                try? await Task.sleep(for: .seconds(2))
                if !Task.isCancelled { copied = false }
            }
        }
    }

    @MainActor
    private static func copyToPasteboard(_ password: String) -> Bool {
        #if os(macOS)
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        let item = NSPasteboardItem()
        guard item.setString(password, forType: .string),
              item.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")) else {
            return false
        }
        return pasteboard.writeObjects([item])
        #else
        UIPasteboard.general.setItems(
            [[UTType.utf8PlainText.identifier: password]],
            options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(60)]
        )
        return true
        #endif
    }
}

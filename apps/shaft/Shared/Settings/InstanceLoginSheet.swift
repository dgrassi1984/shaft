import SHAFTKit
import SwiftUI

struct InstanceLoginSheet: View {
    let store: InstanceKeysStore
    @Environment(\.dismiss) private var dismiss
    @State private var form: InstanceLoginForm

    init(store: InstanceKeysStore, key: InstanceKey, login: InstanceKeyLogin) {
        self.store = store
        _form = State(initialValue: InstanceLoginForm(key: key, login: login))
    }

    var body: some View {
        @Bindable var form = form
        NavigationStack {
            Form {
                Section {
                    Text("\(store.instance) wants to sign in to \(form.login.hosts.joined(separator: ", ")).")
                        .textSelection(.enabled)
                    if let url = form.login.url {
                        Text(url).textSelection(.enabled)
                    }
                    ForEach(form.login.uses.indices, id: \.self) { index in
                        Text(form.login.uses[index])
                    }
                }
                .listRowBackground(Color.elevated)

                Section {
                    if form.login.needs.contains("username") {
                        labelled("User name") {
                            TextField("User name", text: $form.username,
                                      prompt: Text(form.hasStoredUsername ? form.address ?? "" : "User name"))
                                .textContentType(.username)
                                .autocorrectionDisabled()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                #endif
                        }
                        .disabled(store.saving || form.hasWarning)
                    }
                    if form.login.needs.contains("password") {
                        labelled("Password") {
                            SecureField("Password", text: $form.password,
                                        prompt: Text(form.hasStoredPassword ? "Unchanged" : "Password"))
                                .textContentType(.password)
                        }
                        .disabled(store.saving || form.hasWarning)
                    }
                    if let message = form.message {
                        Text(message).foregroundStyle(Color.warning)
                    }
                } footer: {
                    Text("SHAFT signs in for \(store.instance) and sends these only to the hosts above. "
                         + "\(store.instance) never sees the password or the session. "
                         + "Fill it in only if you recognise the service.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("settings.instance.login.editor")
            .navigationTitle(form.name)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(form.hasWarning ? "Done" : "Cancel") {
                        form.cancel()
                        dismiss()
                    }
                    .disabled(store.saving)
                }
                if !form.hasWarning {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Save") {
                            Task {
                                if await form.submit(to: store) { dismiss() }
                            }
                        }
                        .disabled(!form.canSave(saving: store.saving))
                    }
                }
            }
        }
        .interactiveDismissDisabled(store.saving)
        .onDisappear { form.clearSecret() }
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 520, minHeight: 360, idealHeight: 420)
        #endif
    }

    @ViewBuilder
    private func labelled<Field: View>(_ title: LocalizedStringKey, @ViewBuilder _ field: () -> Field) -> some View {
        #if os(iOS)
        LabeledContent(title) { field().multilineTextAlignment(.trailing) }
        #else
        field()
        #endif
    }
}

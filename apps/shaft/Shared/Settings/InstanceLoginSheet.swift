import SHAFTKit
import SwiftUI

struct InstanceLoginSheet: View {
    let store: InstanceKeysStore
    @Environment(\.dismiss) private var dismiss
    @State private var form: InstanceLoginForm
    @State private var choosingDevices = false

    init(store: InstanceKeysStore, key: InstanceKey, login: InstanceKeyLogin) {
        self.store = store
        _form = State(initialValue: InstanceLoginForm(key: key, login: login))
    }

    var body: some View {
        Group {
            if choosingDevices, let cloud = form.login.cloud {
                InstanceDevicesSheet(store: store, name: form.name, login: form.login, cloud: cloud)
            } else {
                loginPage
            }
        }
        .onDisappear { form.clearSecret() }
    }

    @ViewBuilder
    private var loginPage: some View {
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

                if let cloud = form.login.cloud {
                    Section {
                        Text("Connects only to \(cloud.servers.joined(separator: ", ")), over the internet. It never looks for the device on your network.")
                            .textSelection(.enabled)
                    }
                    .listRowBackground(Color.elevated)
                    CloudActionSections(cloud: cloud)
                }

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
                    let privateValues = form.login.cloud == nil ? "the password or the session" : "the password, session or device keys"
                    Text("SHAFT signs in for \(store.instance) and sends your sign-in details only to the sign-in hosts above. "
                         + "\(store.instance) never sees \(privateValues). "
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
                                if await form.submit(to: store) {
                                    if form.login.cloud != nil {
                                        choosingDevices = true
                                    } else {
                                        dismiss()
                                    }
                                }
                            }
                        }
                        .disabled(!form.canSave(saving: store.saving))
                    }
                }
            }
        }
        .interactiveDismissDisabled(store.saving)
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

/// What a cloud login can say to a device, word for word: shown before the password and again with the devices.
private struct CloudActionSections: View {
    let cloud: InstanceKeyCloud

    var body: some View {
        actionSection("Reads", actions: cloud.actions.filter { $0.kind == "read" })
        actionSection("Commands", actions: cloud.actions.filter { $0.kind != "read" })
        Section("What Else Is Sent") {
            Text(verbatim: cloud.wire.joined(separator: "\n"))
                .font(.footnote.monospaced())
                .textSelection(.enabled)
        }
        .listRowBackground(Color.elevated)
    }

    private func actionSection(_ title: LocalizedStringKey, actions: [InstanceKeyCloud.Action]) -> some View {
        Section(title) {
            if actions.isEmpty {
                Text("None.").foregroundStyle(Color.textSecondary)
            }
            ForEach(actions, id: \.name) { action in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(action.about)
                    Text(action.name)
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                    Text(verbatim: action.sends)
                        .font(.footnote.monospaced())
                        .textSelection(.enabled)
                    if action.unsure {
                        Text("Called a read, but what it sends may do more than ask. Check it.")
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                    }
                }
            }
        }
        .listRowBackground(Color.elevated)
    }
}

struct InstanceDevicesSheet: View {
    let store: InstanceKeysStore
    @State private var form: InstanceDevicesForm
    @Environment(\.dismiss) private var dismiss

    init(store: InstanceKeysStore, name: String, login: InstanceKeyLogin, cloud: InstanceKeyCloud) {
        self.store = store
        _form = State(initialValue: InstanceDevicesForm(name: name, login: login, cloud: cloud))
    }

    var body: some View {
        @Bindable var form = form
        NavigationStack {
            Form {
                Section("Devices") {
                    if form.cloud.devices.isEmpty {
                        Text("No devices found yet.").foregroundStyle(Color.textSecondary)
                    }
                    ForEach(form.cloud.devices) { device in
                        Toggle(isOn: Binding(
                            get: { form.allowed.contains(device.id) },
                            set: { allowed in
                                if allowed {
                                    form.allowed.insert(device.id)
                                } else {
                                    form.allowed.remove(device.id)
                                }
                            }
                        )) {
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(device.name)
                                Text(device.id)
                                    .font(.footnote.monospaced())
                                    .foregroundStyle(Color.textSecondary)
                            }
                        }
                        .accessibilityLabel(Text("\(device.name), \(device.id)"))
                        .disabled(!form.canSave(saving: store.saving))
                    }
                }
                .listRowBackground(Color.elevated)

                if !form.commandActions.isEmpty {
                    Section {
                        Toggle("Allow commands", isOn: $form.commands)
                            .accessibilityLabel("Allow commands")
                            .disabled(!form.canSave(saving: store.saving))
                    } footer: {
                        Text("Off, \(store.instance) can only read.")
                            .foregroundStyle(Color.textSecondary)
                    }
                    .listRowBackground(Color.elevated)
                }

                Section {
                    Button("Find Devices Again") { Task { await form.find(to: store) } }
                        .foregroundStyle(Color.brand)
                        .disabled(!form.canFind(saving: store.saving))
                    if let message = form.message {
                        Text(message).foregroundStyle(Color.warning)
                    }
                }
                .listRowBackground(Color.elevated)

                CloudActionSections(cloud: form.cloud)
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("settings.instance.login.devices")
            .navigationTitle(form.name)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                        .disabled(store.saving)
                }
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
        .interactiveDismissDisabled(store.saving)
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 520, minHeight: 360, idealHeight: 420)
        #endif
    }
}

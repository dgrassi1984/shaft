import SHAFTKit
import SwiftUI

enum InstanceKeySheetTarget: Identifiable {
    case add
    case replace(InstanceKey)
    case login(InstanceKey, InstanceKeyLogin)
    case devices(InstanceKey, InstanceKeyLogin, InstanceKeyCloud)
    case account(InstanceKey)

    var id: String {
        switch self {
        case .add: "add"
        case .replace(let key): "replace:\(key.name)"
        case .login(let key, _): "login:\(key.name)"
        case .devices(let key, _, _): "devices:\(key.name)"
        case .account(let key): "account:\(key.name)"
        }
    }

    var replacing: InstanceKey? {
        if case .replace(let key) = self { return key }
        return nil
    }
}

struct InstanceKeysSection: View {
    let store: InstanceKeysStore
    @Binding var sheet: InstanceKeySheetTarget?
    @Binding var confirmingDelete: InstanceKey?

    var body: some View {
        Section {
            if store.unsupported, let error = store.loadError {
                Text(error).foregroundStyle(Color.textSecondary)
            } else {
                LoadWarnings(store.loadError) { await store.load() }
            }
            if let keys = store.keys {
                if keys.isEmpty && store.loadError == nil {
                    Text("No keys yet.")
                        .foregroundStyle(Color.textSecondary)
                } else {
                    ForEach(keys.sorted { needsReview($0) && !needsReview($1) }) { key in
                        keyRow(key)
                    }
                }
                Button("Add Key…") { sheet = .add }
                    .foregroundStyle(Color.brand)
                    .disabled(store.saving || store.deleting != nil)
            } else if store.loadError == nil {
                LoadPending("Loading keys…")
            }
        } header: {
            Text("Keys")
        } footer: {
            Text("\(store.instance) uses a key by name in its web requests, only to the hosts you list. "
                 + "Neither it nor this app can see an API key again. "
                 + "Then tell it in chat what the key is for, never the key itself. "
                 + "For a service with a user name and password, including devices in their maker's cloud, "
                 + "ask \(store.instance) to set it up. It then appears here for you to fill in. "
                 + "Accounts \(store.instance) signs up for in your browser also appear here, where you can view, copy, change or delete their password.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func needsReview(_ key: InstanceKey) -> Bool {
        guard let login = key.login else { return false }
        return login.state == "waiting" || login.state == "changed" || login.state == "code"
            || (login.state == "ready" && login.cloud?.devices.contains(where: \.allowed) == false)
    }

    private func keyRow(_ key: InstanceKey) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(key.name)
                .font(.body.monospaced().weight(.medium))
                .foregroundStyle(Color.textPrimary)
            if key.isGoogle {
                if let address = key.address, !address.isEmpty {
                    Text("Google account \(address)")
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                } else {
                    Text("Google account")
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                }
            }
            let hosts = key.login?.hosts ?? key.hosts
            if !hosts.isEmpty {
                Text(hosts.joined(separator: ", "))
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
            if (key.isLogin || key.isAccount), let address = key.address, !address.isEmpty {
                Text(address)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
            if key.isAccount {
                Text(InstanceAccountForm.statusLine(for: key.account?.state))
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
            if let login = key.login, let status = loginStatus(login) {
                Text(status)
                    .font(.footnote)
                    .foregroundStyle(["failed", "code"].contains(login.state) ? Color.warning : Color.textSecondary)
            }
            if let added = InstanceKeyForm.formatCreated(key.created) {
                Text("Added \(added)")
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
            }
            HStack(spacing: Design.Space.s16) {
                if key.isLogin, let login = key.login {
                    Button(loginButton(login)) { sheet = .login(key, login) }
                        .foregroundStyle(Color.brand)
                        .disabled(store.saving || store.deleting != nil)
                    if let cloud = login.cloud, login.state == "ready" || login.state == "failed" {
                        Button("Devices…") { sheet = .devices(key, login, cloud) }
                            .foregroundStyle(Color.brand)
                            .disabled(store.saving || store.deleting != nil)
                    }
                } else if key.isAccount {
                    Button("Open…") { sheet = .account(key) }
                        .foregroundStyle(Color.brand)
                        .accessibilityLabel("Open \(key.name)")
                        .disabled(store.saving || store.deleting != nil)
                } else if !key.isGoogle && !key.isLogin && !key.isAccount {
                    Button("Replace…") { sheet = .replace(key) }
                        .foregroundStyle(Color.brand)
                        .disabled(store.saving || store.deleting != nil)
                }
                Button("Delete", role: .destructive) { confirmingDelete = key }
                    .accessibilityLabel("Delete \(key.name)")
                    .disabled(store.saving || store.deleting != nil)
                if store.deleting == key.name {
                    ProgressView().controlSize(.small)
                }
            }
            .buttonStyle(.borderless)
            .padding(.top, Design.Space.s4)
        }
    }

    private func loginStatus(_ login: InstanceKeyLogin) -> String? {
        if login.state == "ready", let cloud = login.cloud {
            let names = cloud.devices.filter(\.allowed).map(\.name).joined(separator: ", ")
            if names.isEmpty { return "No device allowed yet" }
            return cloud.commands ? "Reads and commands \(names)" : "Reads \(names)"
        }
        return switch login.state {
        case "waiting":
            if let account = login.account, !account.isEmpty {
                "Uses the login saved as \(account); waiting for your approval"
            } else {
                login.needs.contains("password") ? "Waiting for your user name and password" : "Waiting for your user name"
            }
        case "code": "Needs a code to sign in" + (login.problem.map { ": \($0)" } ?? "")
        case "changed": "It wants to change how it signs in"
        case "failed": "Last sign-in failed: \(login.problem ?? "The service refused the sign-in.")"
        default: nil
        }
    }

    private func loginButton(_ login: InstanceKeyLogin) -> String {
        switch login.state {
        case "waiting": login.account?.isEmpty == false ? "Approve…" : "Fill In…"
        case "code": "Enter Code…"
        case "changed": "Review…"
        default: login.account?.isEmpty == false ? "Review…" : "Edit…"
        }
    }
}

/// Sheet, delete confirmation, and error alert owned outside any `Section` inside a `Form`.
struct InstanceKeysControls: ViewModifier {
    let store: InstanceKeysStore?
    @Binding var sheet: InstanceKeySheetTarget?
    @Binding var confirmingDelete: InstanceKey?

    func body(content: Content) -> some View {
        content
            .sheet(item: $sheet) { target in
                if let store {
                    switch target {
                    case .login(let key, let login):
                        InstanceLoginSheet(store: store, key: key, login: login)
                    case .devices(let key, let login, let cloud):
                        InstanceDevicesSheet(store: store, name: key.name, login: login, cloud: cloud)
                    case .account(let key):
                        InstanceAccountSheet(store: store, key: key)
                    case .add, .replace:
                        InstanceKeySheet(store: store, replacing: target.replacing)
                    }
                }
            }
            .confirmationDialog(
                confirmingDelete.map { "Delete “\($0.name)”?" } ?? "",
                isPresented: Binding(
                    get: { confirmingDelete != nil },
                    set: { if !$0 { confirmingDelete = nil } }
                ),
                titleVisibility: .visible,
                presenting: confirmingDelete
            ) { key in
                Button("Delete", role: .destructive) {
                    confirmingDelete = nil
                    guard let store else { return }
                    Task { await store.delete(name: key.name) }
                }
            } message: { key in
                if key.isGoogle {
                    if let address = key.address, !address.isEmpty {
                        Text("This removes the Google login (\(address)). To use it again, it must be signed in again from the terminal on the server Mac.")
                    } else {
                        Text("This removes the Google login. To use it again, it must be signed in again from the terminal on the server Mac.")
                    }
                } else if key.isLogin {
                    Text("This removes the stored sign-in. \(store?.instance ?? "This instance") will no longer be able to use this login.")
                } else if key.isAccount {
                    Text("This removes the saved login from SHAFT. \(store?.instance ?? "This instance") will no longer be able to sign in with it. The account on the site stays.")
                } else {
                    Text("\(store?.instance ?? "This instance") will no longer be able to use this key.")
                }
            }
            .alert("Couldn't delete key", isPresented: Binding(
                get: { store?.deleteError != nil },
                set: { if !$0 { store?.clearDeleteError() } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(store?.deleteError ?? "")
            }
    }
}

struct InstanceKeySheet: View {
    let store: InstanceKeysStore
    @Environment(\.dismiss) private var dismiss
    @State private var form: InstanceKeyForm
    @State private var showAdvanced: Bool
    @State private var confirmingReplace = false

    init(store: InstanceKeysStore, replacing: InstanceKey? = nil) {
        self.store = store
        let initial = InstanceKeyForm(replacing: replacing)
        _form = State(initialValue: initial)
        _showAdvanced = State(initialValue: initial.hasCustomAdvanced)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    if form.isReplacing {
                        LabeledContent("Name") {
                            Text(form.name).font(.body.monospaced())
                        }
                    } else {
                        labelled("Name") {
                            TextField("Name", text: $form.name, prompt: Text("github"))
                                .autocorrectionDisabled()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                #endif
                                .disabled(store.saving)
                        }
                    }
                    labelled("Key") {
                        SecureField("Key", text: $form.value,
                                    prompt: Text(form.isReplacing ? "Paste a new key" : "Paste the key"))
                            .autocorrectionDisabled()
                            #if os(iOS)
                            .textInputAutocapitalization(.never)
                            .textContentType(.oneTimeCode)
                            #endif
                            .disabled(store.saving)
                    }
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        labelled("Hosts") {
                            TextField("Hosts", text: $form.hostsText, prompt: Text("api.github.com"))
                                .autocorrectionDisabled()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                #endif
                                .disabled(store.saving)
                        }
                        Text("Comma or space separated; a pasted URL is fine.")
                            .font(.caption)
                            .foregroundStyle(Color.textSecondary)
                    }
                    DisclosureGroup("Advanced", isExpanded: $showAdvanced.uxDisclosure()) {
                        labelled("Header") {
                            TextField("Header", text: $form.header, prompt: Text("Authorization"))
                                .autocorrectionDisabled()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                #endif
                                .disabled(store.saving)
                        }
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            labelled("Scheme") {
                                TextField("Scheme", text: $form.scheme, prompt: Text("Bearer"))
                                    .autocorrectionDisabled()
                                    #if os(iOS)
                                    .textInputAutocapitalization(.never)
                                    #endif
                                    .disabled(store.saving)
                            }
                            Text("Leave empty to send the key as the raw header value.")
                                .font(.caption)
                                .foregroundStyle(Color.textSecondary)
                        }
                    }
                } footer: {
                    Text("\(store.instance) uses a key by name in its web requests, only to the hosts you list. "
                         + "Neither it nor this app can see the value again. "
                         + "Then tell it in chat what the key is for, never the key itself.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)

                if let conflict = form.existingConflict {
                    Section {
                        Text(conflict)
                            .foregroundStyle(Color.warning)
                        Button("Replace the existing key") { confirmingReplace = true }
                            .foregroundStyle(Color.warning)
                            .disabled(!form.canSave(saving: store.saving))
                    }
                    .listRowBackground(Color.elevated)
                }

                if let error = form.error {
                    Section {
                        Text(error)
                            .foregroundStyle(Color.warning)
                    }
                    .listRowBackground(Color.elevated)
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("settings.instance.key.editor")
            .navigationTitle(form.isReplacing ? "Replace Key" : "Add Key")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        form.cancel()
                        dismiss()
                    }
                    .disabled(store.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save(replace: false) }
                        .disabled(!form.canSave(saving: store.saving))
                }
            }
        }
        .interactiveDismissDisabled(store.saving)
        .onChange(of: form.name) { _, _ in form.nameDidChange() }
        .onDisappear { form.clearSecret() }
        .confirmationDialog("Replace “\(form.trimmedName)”?", isPresented: $confirmingReplace,
                            titleVisibility: .visible) {
            Button("Replace", role: .destructive) { save(replace: true) }
        } message: {
            Text("This overwrites the stored key named \(form.trimmedName) for \(store.instance).")
        }
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 520, minHeight: 360, idealHeight: 420)
        #endif
        .staysThroughQuit()
    }

    /// A grouped form draws a field's title on the Mac only: on iOS the placeholder alone would look like a value.
    @ViewBuilder
    private func labelled<Field: View>(_ title: LocalizedStringKey, @ViewBuilder _ field: () -> Field) -> some View {
        #if os(iOS)
        LabeledContent(title) { field().multilineTextAlignment(.trailing) }
        #else
        field()
        #endif
    }

    private func save(replace: Bool) {
        Task {
            if await form.submit(to: store, replace: replace) {
                dismiss()
            }
        }
    }
}

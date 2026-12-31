import SHAFTKit
import SwiftUI

struct AddGoogleAccountSheet: View {
    let local: APIClient
    let relogin: GoogleRelogin
    @State var model: AddGoogleAccountModel
    let done: () -> Void
    @Environment(\.openURL) private var openURL
    @Environment(\.dismiss) private var dismiss
    @State private var waiting: Task<Void, Never>?
    @State private var cancelling = false

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s16) {
                    Text("Add Google Account").font(.largeTitle.bold())
                    if let missing = model.missing {
                        Label("Signed in as \(model.email).", systemImage: "checkmark.circle.fill")
                        if !missing.isEmpty {
                            Text("Google did not grant \(missing.joined(separator: ", ")).")
                                .foregroundStyle(Color.warning)
                        }
                    } else if model.loaded {
                        clientSection.disabled(waiting != nil || model.saving)
                        accountSection
                    } else if model.error != nil {
                        Button("Try again") { Task { await model.load(local) } }
                    } else {
                        ProgressView("Loading Google clients…")
                    }
                    if let error = model.error { Text(error).foregroundStyle(Color.warning) }
                    Text("Adding an account grants nothing to this instance. Choose what it can use in Access.")
                        .foregroundStyle(Color.textSecondary)
                }
                .padding(Design.Space.s24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            HStack {
                Spacer()
                if model.missing != nil {
                    Button("Done", action: done).keyboardShortcut(.defaultAction)
                } else {
                    Button(waiting == nil ? "Close" : "Cancel") {
                        if waiting != nil {
                            cancelSignIn()
                        } else {
                            dismiss()
                        }
                    }
                    .disabled(cancelling)
                    .keyboardShortcut(.cancelAction)
                }
            }
            .padding(.horizontal, Design.Space.s24)
            .padding(.vertical, Design.Space.s16)
            .overlay(alignment: .top) { Rectangle().fill(Color.hairline).frame(height: 1) }
        }
        .frame(minWidth: 640, idealWidth: 700, minHeight: 470, idealHeight: 620)
        .staysThroughQuit()
        .background(Color.canvas)
        .uxScreen("settings.access.add_google_account")
        .task { await model.load(local) }
        .onDisappear { cancelSignIn() }
    }

    private var clientSection: some View {
        @Bindable var model = model
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Google Cloud client").font(.headline)
            if !model.clients.isEmpty {
                Picker("Client", selection: $model.client) {
                    ForEach(model.clients, id: \.self) { name in
                        Text("Use the one SHAFT already has (\(name))").tag(Optional(name))
                    }
                    Text("Set up another").tag(nil as String?)
                }
                .labelsHidden()
            }
            Text("An Internal client signs in only people in its own organisation.")
                .foregroundStyle(Color.textSecondary)
            if model.client == nil {
                ForEach(Array(GoogleSetupStage.cards.enumerated()),
                        id: \.element) { index, stage in
                    DisclosureGroup("\(index + 1). \(GoogleSetupSheet.title(stage))") {
                        GoogleCloudCard(stage: stage, chosen: Set(AccessRow.google), name: "your instance",
                                        showNeeded: false) { EmptyView() }
                            .padding(.top, Design.Space.s8)
                    }
                    .padding(Design.Space.s12)
                    .elevatedBlock()
                }
                // A label of its own: the field starts filled in, so its placeholder never shows.
                LabeledContent("Client name") {
                    TextField("Client name", text: $model.clientName)
                        .textFieldStyle(.roundedBorder)
                        .labelsHidden()
                }
                if !model.validClientName {
                    Text("Choose an unused client name. Start with a lowercase letter, use up to 31 letters, "
                         + "digits or hyphens, and leave off -web.")
                        .foregroundStyle(Color.warning)
                }
                GoogleClientJSONDrop(disabled: !model.validClientName, choose: {
                    GoogleClientJSONDrop.choose(save)
                }, save: save)
            }
            if model.saving { ProgressView("Saving the client…") }
        }
    }

    private var accountSection: some View {
        @Bindable var model = model
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Google account").font(.headline)
            LabeledContent("Email address") {
                TextField("Email address", text: $model.address, prompt: Text("you@example.com"))
                    .textFieldStyle(.roundedBorder)
                    .labelsHidden()
            }
            .disabled(waiting != nil)
            LabeledContent("Name in SHAFT") {
                TextField("Name in SHAFT", text: Binding(get: { model.alias }, set: model.editAlias),
                          prompt: Text("work"))
                    .textFieldStyle(.roundedBorder)
                    .labelsHidden()
            }
            .disabled(waiting != nil)
            if !model.email.isEmpty && !model.validAddress {
                Text("Enter a Google email address.").foregroundStyle(Color.warning)
            }
            if !model.validAlias && (!model.email.isEmpty || !model.alias.isEmpty) {
                Text("Choose an unused name. Start with a lowercase letter and use up to 31 lowercase letters, "
                     + "digits or hyphens. The name clients is reserved.")
                    .foregroundStyle(Color.warning)
            }
            if waiting != nil {
                ProgressView(cancelling ? "Cancelling Google sign-in…" : "Waiting for Google sign-in…")
                    .controlSize(.small)
            } else {
                Text("Tick every box on Google's consent page, then come back here.")
                    .foregroundStyle(Color.textSecondary)
                Button("Sign in with Google", action: signIn)
                    .buttonStyle(ProminentAction())
                    .disabled(!model.canSignIn || relogin.running)
            }
        }
    }

    private func save(_ file: URL) {
        guard waiting == nil else { return }
        Task { await model.save(file, local: local) }
    }

    private func signIn() {
        guard let client = model.client, model.canSignIn else { return }
        model.error = nil
        waiting = relogin.addAccount(alias: model.alias, address: model.email, client: client, openURL: { openURL($0) },
                                    finish: { state in
            if !cancelling { waiting = nil }
            if state.state == "done" {
                model.missing = state.missing ?? []
            } else {
                model.error = state.error ?? "Google sign-in did not finish."
            }
        }, failed: { message in
            if !cancelling { waiting = nil }
            model.error = message
        })
    }

    private func cancelSignIn() {
        guard let waiting, !cancelling else { return }
        cancelling = true
        waiting.cancel()
        Task {
            await waiting.value
            self.waiting = nil
            cancelling = false
        }
    }
}

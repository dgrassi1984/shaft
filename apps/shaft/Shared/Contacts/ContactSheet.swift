import SHAFTKit
import SwiftUI

struct ContactSheet: View {
    let route: ContactSheetRoute
    let store: ContactsStore
    let instances: [String]
    let isDemo: Bool
    let show: (ContactSheetRoute?) -> Void

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                switch route {
                case .paste:
                    PasteContactInvitation(show: show)
                case .invite:
                    CreateContactInvitation(store: store, instances: instances, isDemo: isDemo, show: show)
                case .accept(let link):
                    AcceptContactInvitation(link: link, store: store, instances: instances, show: show)
                case .contact(let id):
                    if let contact = store.response?.contacts.first(where: { $0.id == id }) {
                        ContactDetail(contact: contact, store: store, instances: instances, isDemo: isDemo, show: show)
                    } else if store.response == nil && store.loadError == nil {
                        ProgressView("Checking server…")
                    } else {
                        Text("This contact is unavailable.").foregroundStyle(Color.textSecondary)
                    }
                }
                if store.busy { ProgressView().controlSize(.small).padding(.bottom, Design.Space.s8) }
                if let error = store.actionError {
                    Text(error).foregroundStyle(Color.warning).padding(Design.Space.s12)
                }
            }
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(dismissLabel) { show(nil) }.disabled(store.busy)
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 380)
    }

    private var dismissLabel: LocalizedStringKey {
        switch route {
        case .contact: "Done"
        case .invite, .paste, .accept: "Cancel"
        }
    }

    private var title: LocalizedStringKey {
        switch route {
        case .invite: "Invite a Contact"
        case .paste: "Paste Invitation Link"
        case .accept: "Contact Invitation"
        case .contact: "Contact"
        }
    }
}

private struct PasteContactInvitation: View {
    let show: (ContactSheetRoute?) -> Void
    @State private var pasted = ""

    var body: some View {
        Section {
            TextField("Invitation Link", text: $pasted, axis: .vertical)
                #if os(iOS)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                #endif
            PasteButton(payloadType: String.self) { strings in
                if let text = strings.first { pasted = text }
            }
            .labelStyle(.titleAndIcon)
            Button("Continue") {
                if let link = ContactInvitationLink(pasted) { show(.accept(link)) }
            }
            .disabled(ContactInvitationLink(pasted) == nil)
        } footer: {
            if !pasted.isEmpty, ContactInvitationLink(pasted) == nil {
                Text("Paste a SHAFT invitation link.").foregroundStyle(Color.warning)
            }
        }
        .listRowBackground(Color.elevated)
        .settingsForm()
    }
}

struct ContactFields {
    var name = ""
    var instance = ""
    var card = ""

    init() {}

    init(_ contact: Contact) {
        name = contact.name
        instance = contact.instance
        card = contact.card
    }

    var trimmedName: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    var isValid: Bool {
        (1...60).contains(trimmedName.unicodeScalars.count) && !instance.isEmpty && card.unicodeScalars.count <= 4_000
    }
}

struct ContactFieldsSection: View {
    @Binding var fields: ContactFields
    let instances: [String]
    var isInvitation = false

    var body: some View {
        Section {
            if isInvitation {
                LabeledContent("Contact's Name") {
                    TextField("Contact's Name", text: $fields.name, prompt: Text(verbatim: ""))
                        .textFieldStyle(.roundedBorder)
                        .labelsHidden()
                }
            } else {
                TextField("Name", text: $fields.name)
            }
            Picker(isInvitation ? LocalizedStringKey("Your Instance") : "Instance", selection: $fields.instance) {
                Text("Choose an Instance").tag("")
                if !fields.instance.isEmpty, !instances.contains(fields.instance) {
                    Text(fields.instance).tag(fields.instance)
                }
                ForEach(instances, id: \.self) { Text($0).tag($0) }
            }
            if isInvitation {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("What They May Know").accessibilityHidden(true)
                    TextField("What They May Know", text: $fields.card, prompt: Text(verbatim: ""), axis: .vertical)
                        .textFieldStyle(.roundedBorder)
                        .lineLimit(3...8)
                }
            } else {
                TextField("What the contact may know", text: $fields.card, axis: .vertical)
                    .lineLimit(3...8)
            }
        } footer: {
            if isInvitation {
                Text("Replies to this contact draw only on this text and what you two have already written. Leave out anything you would not tell them.")
                    .foregroundStyle(Color.textSecondary)
            }
            if fields.trimmedName.unicodeScalars.count > 60 {
                Text("Use up to 60 characters for the name.").foregroundStyle(Color.warning)
            }
            if fields.card.unicodeScalars.count > 4_000 {
                Text("Use up to 4,000 characters for the card.").foregroundStyle(Color.warning)
            }
        }
        .listRowBackground(Color.elevated)
    }
}

private struct CreateContactInvitation: View {
    let store: ContactsStore
    let instances: [String]
    let isDemo: Bool
    let show: (ContactSheetRoute?) -> Void
    @State private var fields = ContactFields()
    @State private var introduction = ""

    var body: some View {
        Group {
            ContactFieldsSection(fields: $fields, instances: instances, isInvitation: true)
            Section {
                LabeledContent("Your Name") {
                    TextField("Your Name", text: $introduction, prompt: Text(verbatim: ""))
                        .textFieldStyle(.roundedBorder)
                        .labelsHidden()
                }
            } footer: {
                Text("Shown to them in the invitation.").foregroundStyle(Color.textSecondary)
                if introduction.unicodeScalars.count > 60 {
                    Text("Use up to 60 characters for your name.").foregroundStyle(Color.warning)
                }
            }
            .listRowBackground(Color.elevated)
            Section {
                Button("Create Invitation") {
                    Task {
                        let from = introduction.trimmingCharacters(in: .whitespacesAndNewlines)
                        let answer = await store.apply {
                            try await $0.inviteContact(name: fields.trimmedName, instance: fields.instance,
                                                       card: fields.card, from: from.isEmpty ? nil : from)
                        }
                        if let contact = answer?.contact { show(.contact(contact.id)) }
                    }
                }
                .disabled(!fields.isValid || introduction.unicodeScalars.count > 60 || store.busy
                          || store.response?.canInvite != true || isDemo)
            }
            .listRowBackground(Color.elevated)
        }
        .disabled(store.busy)
        .settingsForm()
    }
}

private struct AcceptContactInvitation: View {
    let link: ContactInvitationLink
    let store: ContactsStore
    let instances: [String]
    let show: (ContactSheetRoute?) -> Void
    @State private var fields = ContactFields()
    @State private var preview: ContactInvitationPreview?
    @State private var previewError: String?
    @State private var retry = 0

    var body: some View {
        Group {
            Section {
                if let preview {
                    let from = preview.from.flatMap { $0.isEmpty ? nil : $0 } ?? String(localized: "Someone")
                    Text("\(from) says they want to connect.")
                    Text("Not Verified").foregroundStyle(Color.warning)
                    Text("The code you compare next verifies who sent the invitation.")
                        .foregroundStyle(Color.textSecondary)
                    LabeledContent("Mailbox", value: URLComponents(string: preview.mailbox)?.host ?? preview.mailbox)
                } else if store.response?.ready == false {
                    ContactSetupRows(store: store)
                } else if let error = previewError ?? store.loadError {
                    Text(error).foregroundStyle(Color.warning)
                    Button("Try Again") {
                        if store.response == nil { Task { await store.refresh() } } else { retry += 1 }
                    }
                } else {
                    ProgressView("Reading invitation…")
                }
            }
            .listRowBackground(Color.elevated)
            if preview != nil {
                ContactFieldsSection(fields: $fields, instances: instances, isInvitation: true)
            }
            Section {
                if preview != nil {
                    Button("Accept") {
                        Task {
                            let answer = await store.apply {
                                try await $0.acceptContact(link, name: fields.trimmedName, instance: fields.instance,
                                                           card: fields.card)
                            }
                            if let contact = answer?.contact { show(.contact(contact.id)) }
                        }
                    }
                    .disabled(!fields.isValid || store.busy)
                }
                Button("Decline", role: .cancel) { show(nil) }.disabled(store.busy)
            }
            .listRowBackground(Color.elevated)
        }
        .disabled(store.busy)
        .settingsForm()
        .task(id: PreviewRequest(ready: store.response?.ready == true, retry: retry)) {
            guard store.response?.ready == true, preview == nil else { return }
            previewError = nil
            do {
                let answer = try await store.client.openContactInvitation(link)
                try Task.checkCancellation()
                preview = answer.invitation
                if fields.name.isEmpty, let from = answer.invitation?.from { fields.name = from }
                if preview == nil { previewError = String(localized: "The server did not return an invitation.") }
            } catch {
                if !Task.isCancelled {
                    previewError = APIError.from(error)?.message ?? error.localizedDescription
                }
            }
        }
    }

    private struct PreviewRequest: Equatable {
        let ready: Bool
        let retry: Int
    }
}

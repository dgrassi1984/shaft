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
                case .contact(let id), .topic(let id, _):
                    if let contact = store.response?.contacts.first(where: { $0.id == id }) {
                        ContactDetail(contact: contact, store: store, instances: instances, isDemo: isDemo, show: show,
                                      initialTopic: route.initialTopic)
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
            .uxScreen(route.uxName)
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
        .sheetFrame(minWidth: isDetail ? 480 : 360, minHeight: isDetail ? 600 : 380)
    }

    /// A contact's details hold its pairing, topics, replies and settings: room for them on the Mac.
    private var isDetail: Bool {
        if case .invite = route { return false }
        if case .paste = route { return false }
        if case .accept = route { return false }
        return true
    }

    private var dismissLabel: LocalizedStringKey {
        switch route {
        case .contact, .topic: "Done"
        case .invite, .paste, .accept: "Cancel"
        }
    }

    private var title: LocalizedStringKey {
        switch route {
        case .invite: "Invite a Contact"
        case .paste: "Paste Invitation Link"
        case .accept: "Contact Invitation"
        case .contact, .topic: "Contact"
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
    var person = ""
    var instance = ""

    init() {}

    init(_ contact: Contact) {
        name = contact.name
        person = contact.person
        instance = contact.instance
    }

    var trimmedName: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    var trimmedPerson: String { person.trimmingCharacters(in: .whitespacesAndNewlines) }
    var resolvedPerson: String { trimmedPerson.isEmpty ? trimmedName : trimmedPerson }

    var isValid: Bool {
        (1...60).contains(trimmedName.unicodeScalars.count) && trimmedPerson.unicodeScalars.count <= 60
            && !instance.isEmpty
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
            TextField("Person", text: $fields.person)
            Picker(isInvitation ? LocalizedStringKey("Your Instance") : "Instance", selection: $fields.instance) {
                Text("Choose an Instance").tag("")
                if !fields.instance.isEmpty, !instances.contains(fields.instance) {
                    Text(fields.instance).tag(fields.instance)
                }
                ForEach(instances, id: \.self) { Text($0).tag($0) }
            }
        } footer: {
            if fields.trimmedName.unicodeScalars.count > 60 {
                Text("Use up to 60 characters for the name.").foregroundStyle(Color.warning)
            }
            if fields.trimmedPerson.unicodeScalars.count > 60 {
                Text("Use up to 60 characters for the person’s name.").foregroundStyle(Color.warning)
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
    @State private var firstTopic: ContactTopicFields?
    @State private var introduction = ""

    var body: some View {
        Group {
            ContactFieldsSection(fields: $fields, instances: instances, isInvitation: true)
            FirstContactTopic(topic: $firstTopic, instance: fields.instance, client: store.client)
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
                                                       topics: firstTopic.map { [$0.input] }, from: from.isEmpty ? nil : from,
                                                       person: fields.resolvedPerson)
                        }
                        if let contact = answer?.contact { show(.contact(contact.id)) }
                    }
                }
                .disabled(!fields.isValid || firstTopic?.isValid == false || introduction.unicodeScalars.count > 60 || store.busy
                          || store.response?.canInvite != true || isDemo)
            }
            .listRowBackground(Color.elevated)
        }
        .disabled(store.busy)
        .onChange(of: fields.instance) { firstTopic?.documents = [] }
        .settingsForm()
    }
}

private struct AcceptContactInvitation: View {
    let link: ContactInvitationLink
    let store: ContactsStore
    let instances: [String]
    let show: (ContactSheetRoute?) -> Void
    @State private var fields = ContactFields()
    @State private var firstTopic: ContactTopicFields?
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
                FirstContactTopic(topic: $firstTopic, instance: fields.instance, client: store.client)
            }
            Section {
                if preview != nil {
                    Button("Accept") {
                        Task {
                            let answer = await store.apply {
                                try await $0.acceptContact(link, name: fields.trimmedName, instance: fields.instance,
                                                           topics: firstTopic.map { [$0.input] }, person: fields.resolvedPerson)
                            }
                            if let contact = answer?.contact { show(.contact(contact.id)) }
                        }
                    }
                    .disabled(!fields.isValid || firstTopic?.isValid == false || store.busy)
                }
                Button("Decline", role: .cancel) { show(nil) }.disabled(store.busy)
            }
            .listRowBackground(Color.elevated)
        }
        .disabled(store.busy)
        .onChange(of: fields.instance) { firstTopic?.documents = [] }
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

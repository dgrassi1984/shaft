import SHAFTKit
import SwiftUI

struct ContactDetail: View {
    let contact: Contact
    let store: ContactsStore
    let instances: [String]
    let isDemo: Bool
    let show: (ContactSheetRoute?) -> Void
    @State private var fields: ContactFields
    @State private var confirmation: Confirmation?

    init(contact: Contact, store: ContactsStore, instances: [String], isDemo: Bool,
         show: @escaping (ContactSheetRoute?) -> Void) {
        self.contact = contact
        self.store = store
        self.instances = instances
        self.isDemo = isDemo
        self.show = show
        _fields = State(initialValue: ContactFields(contact))
    }

    var body: some View {
        Group {
            Section(contact.name) {
                Text(contact.state.label)
                switch contact.state {
                case .invited:
                    if let link = contact.invite, let url = URL(string: link) {
                        Text(link).font(.footnote).textSelection(.enabled)
                        ShareLink("Share…", item: url)
                        Button("Copy") {
                            Clipboard.copy(link)
                            Announce.say(String(localized: "Invitation link copied."))
                        }
                        Text("Valid for 24 hours, for one person.").foregroundStyle(Color.textSecondary)
                    }
                case .compare, .waiting:
                    codeRows
                case .ended:
                    Text(endMessage).foregroundStyle(Color.textSecondary)
                default:
                    EmptyView()
                }
            }
            .listRowBackground(Color.elevated)

            ContactFieldsSection(fields: $fields, instances: instances)
                .disabled(isDemo)

            Section {
                Button("Save Changes") {
                    Task {
                        if let answer = await store.apply({
                            try await $0.editContact(contact.id, name: fields.trimmedName,
                                                     instance: fields.instance, card: fields.card)
                        }), let updated = answer.contact ?? answer.contacts.first(where: { $0.id == contact.id }) {
                            fields = ContactFields(updated)
                        }
                    }
                }
                .disabled(!fields.isValid || fields.trimmedName == contact.name && fields.instance == contact.instance
                          && fields.card == contact.card)
                if contact.state == .active {
                    Button("Block…", role: .destructive) { confirmation = .block }
                } else if contact.state == .blocked {
                    Button("Unblock…") { confirmation = .unblock }
                }
                Button("Remove…", role: .destructive) { confirmation = .remove }
            }
            .disabled(isDemo)
            .listRowBackground(Color.elevated)
        }
        .disabled(store.busy)
        .settingsForm()
        .alert(confirmation?.title ?? "", isPresented: Binding(get: { confirmation != nil },
            set: { if !$0 { confirmation = nil } }), presenting: confirmation) { action in
            Button("Cancel", role: .cancel) {}
            Button(action.label, role: action == .unblock ? nil : .destructive) {
                Task { await run(action) }
            }
        } message: { action in
            Text(action.message)
        }
    }

    @ViewBuilder
    private var codeRows: some View {
        if let code = contact.code, code.utf8.count == 6, code.utf8.allSatisfy({ (48...57).contains($0) }) {
            Text("\(code.prefix(3))  \(code.suffix(3))")
                .font(.largeTitle.monospacedDigit())
                .accessibilityLabel(Text(verbatim: code.map(String.init).joined(separator: ", ")))
            Text("Read it to each other by voice or on a video call. Do not send it in the same chat as the link.")
                .foregroundStyle(Color.textSecondary)
            if contact.state == .compare {
                Button("It's the Same") {
                    Task { await store.apply { try await $0.confirmContact(contact.id, same: true) } }
                }
                .disabled(isDemo)
                Button("It's Different", role: .destructive) { confirmation = .different }
                    .disabled(isDemo)
            }
        } else {
            Text("The server did not send a six-digit code.").foregroundStyle(Color.warning)
        }
    }

    private var endMessage: LocalizedStringKey {
        switch contact.reason {
        case .expired: "The invitation expired."
        case .used: "Someone else used the invitation."
        case .declined: "The invitation was declined."
        case .changed: "The codes did not match or a key changed. Someone may have been in the middle."
        case .restored: "A server may have been restored from an older copy. Pair again."
        case .removed: "The other person removed this contact."
        case .lost: "The server lost the connection to this contact."
        case .unknown, nil: "The server did not give a known reason."
        }
    }

    private func run(_ action: Confirmation) async {
        let answer = await store.apply { client in
            switch action {
            case .different: try await client.confirmContact(contact.id, same: false)
            case .block: try await client.blockContact(contact.id)
            case .unblock: try await client.unblockContact(contact.id)
            case .remove: try await client.removeContact(contact.id)
            }
        }
        if action == .remove, answer != nil { show(nil) }
    }

    private enum Confirmation {
        case different, block, unblock, remove

        var title: LocalizedStringKey {
            switch self {
            case .different: "Do the Codes Differ?"
            case .block: "Block This Contact?"
            case .unblock: "Unblock This Contact?"
            case .remove: "Remove This Contact?"
            }
        }

        var label: LocalizedStringKey {
            switch self {
            case .different: "End Contact"
            case .block: "Block"
            case .unblock: "Unblock"
            case .remove: "Remove"
            }
        }

        var message: LocalizedStringKey {
            switch self {
            case .different: "This ends the contact for both people. Someone may have been in the middle."
            case .block: "This contact stays on your list. You can unblock it here."
            case .unblock: "This lets the contact connect again."
            case .remove: "This ends the connection and forgets the contact on this server."
            }
        }
    }
}

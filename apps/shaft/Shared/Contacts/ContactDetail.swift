import SHAFTKit
import SwiftUI

struct ContactDetail: View {
    let contact: Contact
    let store: ContactsStore
    let isDemo: Bool
    let show: (ContactSheetRoute?) -> Void
    @State private var topicEditor: ContactTopicEditorRoute?
    @State private var fields: ContactFields
    @State private var never: String
    @State private var confirmation: Confirmation?
    @State private var limits: ContactMessageLimits?
    @State private var limitsRead = ReadState()
    @State private var limitsGeneration = 0
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.pageChrome) private var pageChrome

    init(contact: Contact, store: ContactsStore, isDemo: Bool,
         show: @escaping (ContactSheetRoute?) -> Void, initialTopic: String? = nil) {
        self.contact = contact
        self.store = store
        self.isDemo = isDemo
        self.show = show
        _topicEditor = State(initialValue: initialTopic.map(ContactTopicEditorRoute.edit))
        _fields = State(initialValue: ContactFields(contact))
        _never = State(initialValue: contact.never)
    }

    var body: some View {
        Group {
            Section {
                HStack(spacing: Design.Space.s12) {
                    ContactAvatar(name: contact.name, state: contact.state, size: 44)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: contact.name).font(.title3.weight(.semibold))
                        HStack(spacing: Design.Space.s4) {
                            Text(contact.state.label).foregroundStyle(contact.statusTint)
                            Text(verbatim: "·").accessibilityHidden(true)
                            Text(verbatim: contact.instance)
                        }
                        .font(.subheadline)
                        .foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)
                switch contact.state {
                case .invited:
                    if let link = contact.invite, let url = URL(string: link) {
                        Text(link).font(.footnote.monospaced()).foregroundStyle(Color.textSecondary)
                            .lineLimit(3).textSelection(.enabled)
                        HStack(spacing: Design.Space.s12) {
                            ShareLink("Share…", item: url)
                            Button("Copy Link") {
                                Clipboard.copy(link)
                                Announce.say(String(localized: "Invitation link copied."))
                            }
                        }
                        .buttonStyle(.bordered)
                        Text(invitationFooter).font(.footnote).foregroundStyle(Color.textSecondary)
                    }
                case .compare, .waiting:
                    codeRows
                case .ended:
                    Text(endMessage).foregroundStyle(Color.textSecondary)
                    Button("Invite Again") {
                        // A pairing that never completed has no messages to lose.
                        if contact.lastAt == nil { Task { await run(.reinvite) } } else { confirmation = .reinvite }
                    }
                        .disabled(isDemo || store.response?.canInvite != true)
                default:
                    EmptyView()
                }
            }
            .listRowBackground(Color.elevated)

            topicsSection

            neverShareSection

            if let level = contact.level {
                replySettings(level)
            }

            ContactFieldsSection(fields: $fields)
                .disabled(isDemo)

            Section {
                if fields.instance != contact.instance, contact.topics.contains(where: { !$0.documents.isEmpty }) {
                    Text("Changing the instance removes documents from their topics and turns those topics off.")
                        .foregroundStyle(Color.textSecondary)
                }
                Button("Save Changes") {
                    Task {
                        if let answer = await store.apply({
                            try await $0.editContact(contact.id, name: fields.trimmedName,
                                                     instance: fields.instance, person: fields.resolvedPerson)
                        }), let updated = answer.contact ?? answer.contacts.first(where: { $0.id == contact.id }) {
                            fields = ContactFields(updated)
                        }
                    }
                }
                .disabled(!fields.isValid || (fields.trimmedName == contact.name && fields.resolvedPerson == contact.person
                                              && fields.instance == contact.instance))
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
        .sheet(item: $topicEditor, onDismiss: { store.actionError = nil }) { route in
            ContactTopicEditor(contactID: contact.id, instance: contact.instance,
                               topic: contact.topics.first { $0.id == route.topicID }, route: route,
                               store: store, isDemo: isDemo)
                .id(contact.instance)
        }
        // Retain the form and its limits while a tab is hidden.
        .task(id: pageChrome == .hidden || contact.level == nil ? nil : scenePhase) {
            guard contact.level != nil, scenePhase != .background, pageChrome != .hidden else { return }
            while !Task.isCancelled {
                await readLimits()
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
            }
        }
        .alert(confirmation?.title ?? "", isPresented: Binding(get: { confirmation != nil },
            set: { if !$0 { confirmation = nil } }), presenting: confirmation) { action in
            Button("Cancel", role: .cancel) {}
            Button(action.label, role: action == .unblock || action == .reinvite ? nil : .destructive) {
                Task { await run(action) }
            }
        } message: { action in
            Text(action.message)
        }
    }

    private var topicsSection: some View {
        Section {
            ForEach(contact.topics) { topic in
                HStack(alignment: .top, spacing: Design.Space.s12) {
                    Button {
                        topicEditor = .edit(topic.id)
                    } label: {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s4) {
                                Text(verbatim: topic.name).foregroundStyle(Color.textPrimary)
                                if topic.hasChangedDocuments { ContactDocumentChangedMark() }
                            }
                            Text(topic.contentsLabel).font(.subheadline).foregroundStyle(Color.textSecondary)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                        .accessibilityElement(children: .combine)
                    }
                    .buttonStyle(.borderless)
                    .accessibilityHint("Opens the topic editor.")
                    Toggle(isOn: Binding(get: { topic.on }, set: { on in
                        Task {
                            await store.apply {
                                try await $0.editContactTopic(contact.id, topic: topic.id, changes: .init(on: on))
                            }
                        }
                    })) {
                        Text("Share \(topic.name)")
                    }
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .disabled(isDemo)
                }
            }
            Button("Add Topic…") { topicEditor = .add }
                .disabled(isDemo || contact.topics.count >= 12)
        } header: {
            Text("What You Can Talk About")
        } footer: {
            if !contact.topics.contains(where: \.on) {
                Text("Nothing chosen: your instance keeps to questions and small talk.")
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .listRowBackground(Color.elevated)
    }

    private var neverShareSection: some View {
        Section {
            TextField("Never Share", text: $never, prompt: Text("What your instance must never share"), axis: .vertical)
                .lineLimit(2...6)
            if never.unicodeScalars.count > 2_000 {
                Text("Use up to 2,000 characters.").foregroundStyle(Color.warning)
            }
            Button("Save Never Share") {
                Task {
                    if let answer = await store.apply({ try await $0.editContact(contact.id, never: never) }),
                       let updated = answer.contact ?? answer.contacts.first(where: { $0.id == contact.id }) {
                        never = updated.never
                    }
                }
            }
            .disabled(never == contact.never || never.unicodeScalars.count > 2_000)
        } header: {
            Text("Never Share")
        }
        .disabled(isDemo)
        .listRowBackground(Color.elevated)
    }

    private func replySettings(_ level: ContactLevel) -> some View {
        Section {
            Picker("Replies", selection: Binding(get: { level }, set: { choice in
                guard choice != .unknown, choice != level else { return }
                Task { await store.apply { try await $0.setContactLevel(contact.id, level: choice) } }
            })) {
                Text("I Approve Every Message").tag(ContactLevel.approve)
                Text("My Instance Writes Freely (Checked)").tag(ContactLevel.free)
                if level == .unknown { Text("Unknown Reply Setting").tag(ContactLevel.unknown) }
            }
            .pickerStyle(.menu)
            .disabled(isDemo)
            if let limits {
                LabeledContent("Received Today", value: "\(limits.incoming) of \(limits.perDay)")
                LabeledContent("Sent Today", value: "\(limits.outgoing) of \(limits.perDay)")
                LabeledContent("Automatic Messages in a Row", value: "\(limits.auto) of \(limits.autoRun)")
            } else if limitsRead.isPending(hasRows: false) {
                LoadPending("Loading reply limits…")
            }
            LoadWarnings(limitsRead.failure) { await readLimits() }
        } header: {
            Text("Replies and Limits")
        }
        .listRowBackground(Color.elevated)
    }

    private func readLimits() async {
        limitsGeneration += 1
        let request = limitsGeneration
        do {
            let result = try await store.client.contactMessages(contact.id)
            guard !Task.isCancelled, limitsGeneration == request else { return }
            if case let .value(answer, _) = result { limits = answer.limits }
            limitsRead.succeed()
        } catch {
            guard !Task.isCancelled, limitsGeneration == request else { return }
            limitsRead.fail(error)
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

    private var invitationFooter: LocalizedStringKey {
        if let expires = contact.expiresAt {
            return "For one person, until \(expires.formatted(date: .abbreviated, time: .shortened)). Send it, then compare the code you both see."
        }
        return "Valid for 24 hours, for one person."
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
        if action == .reinvite {
            if let fresh = await store.reinvite(contact) { show(.contact(fresh.id)) }
            return
        }
        let answer = await store.apply { client in
            switch action {
            case .reinvite: throw CancellationError()       // handled above, through ContactsStore.reinvite
            case .different: try await client.confirmContact(contact.id, same: false)
            case .block: try await client.blockContact(contact.id)
            case .unblock: try await client.unblockContact(contact.id)
            case .remove: try await client.removeContact(contact.id)
            }
        }
        if action == .remove, answer != nil { show(nil) }
    }

    private enum Confirmation {
        case different, block, unblock, remove, reinvite

        var title: LocalizedStringKey {
            switch self {
            case .reinvite: "Invite Again?"
            case .different: "Do the Codes Differ?"
            case .block: "Block This Contact?"
            case .unblock: "Unblock This Contact?"
            case .remove: "Remove This Contact?"
            }
        }

        var label: LocalizedStringKey {
            switch self {
            case .reinvite: "Invite Again"
            case .different: "End Contact"
            case .block: "Block"
            case .unblock: "Unblock"
            case .remove: "Remove"
            }
        }

        var message: LocalizedStringKey {
            switch self {
            case .different: "This ends the contact for both people. Someone may have been in the middle."
            case .reinvite:
                "This makes a new invitation with the same name, instance and topics, and removes the ended contact with its earlier messages."
            case .block: "This contact stays on your list. You can unblock it here."
            case .unblock: "This lets the contact connect again."
            case .remove: "This ends the connection and forgets the contact on this server."
            }
        }
    }
}

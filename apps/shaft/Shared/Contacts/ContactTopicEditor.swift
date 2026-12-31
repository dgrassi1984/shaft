import SHAFTKit
import SwiftUI

enum ContactTopicEditorRoute: Identifiable {
    case add, edit(String)

    var topicID: String? {
        if case .edit(let id) = self { return id }
        return nil
    }
    var id: String { topicID ?? "" }
}

struct ContactTopicEditor: View {
    let contactID: String
    let instance: String
    let route: ContactTopicEditorRoute
    let store: ContactsStore
    let isDemo: Bool
    @State private var fields: ContactTopicFields
    @State private var original: ContactTopicFields
    @State private var review: ContactTopicDocument?
    @State private var confirmingRemoval = false
    @Environment(\.dismiss) private var dismiss

    init(contactID: String, instance: String, topic: ContactTopic?, route: ContactTopicEditorRoute,
         store: ContactsStore, isDemo: Bool) {
        self.contactID = contactID
        self.instance = instance
        self.route = route
        self.store = store
        self.isDemo = isDemo
        let initial = ContactTopicFields(topic)
        _fields = State(initialValue: initial)
        _original = State(initialValue: initial)
    }

    private var contact: Contact? { store.response?.contacts.first { $0.id == contactID } }
    private var topic: ContactTopic? { contact?.topics.first { $0.id == route.topicID } }

    private var changes: ContactTopicInput {
        .init(name: fields.trimmedName == original.trimmedName ? nil : fields.trimmedName,
              note: fields.note == original.note ? nil : fields.note,
              documents: fields.documents == original.documents ? nil : fields.documents)
    }

    private var documentsConflict: Bool {
        guard changes.documents != nil, let topic else { return false }
        return ContactTopicFields(topic).documents != original.documents
    }

    var body: some View {
        NavigationStack {
            Group {
                if route.topicID != nil && topic == nil {
                    Text("This Topic Is Unavailable").foregroundStyle(Color.textSecondary)
                } else {
                    Section {
                        ContactTopicTextFields(fields: $fields).disabled(isDemo)
                    }
                    .listRowBackground(Color.elevated)
                    ContactTopicDocuments(fields: $fields.documents, instance: instance, client: store.client,
                                          shared: topic?.documents ?? [], isDemo: isDemo) { review = $0 }
                    if documentsConflict {
                        Section {
                            Text("The document selection changed. Reopen this topic before editing its documents.")
                                .foregroundStyle(Color.warning)
                        }
                        .listRowBackground(Color.elevated)
                    }
                    if topic != nil && !isDemo {
                        Section {
                            Button("Remove Topic…", role: .destructive) { confirmingRemoval = true }
                        }
                        .listRowBackground(Color.elevated)
                    }
                }
                if let error = store.actionError, review == nil {
                    Text(verbatim: error).foregroundStyle(Color.warning)
                        .listRowBackground(Color.elevated)
                }
            }
            .disabled(store.busy)
            .settingsForm()
            .uxScreen("contact.topic.editor")
            .navigationTitle(route.topicID == nil ? "Add Topic" : "Edit Topic")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(isDemo ? "Done" : "Cancel") { dismiss() }.disabled(store.busy)
                }
                if !isDemo {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Save") { Task { await save() } }
                            .disabled(store.busy || !fields.isValid || documentsConflict || contact?.instance != instance
                                      || route.topicID != nil && topic == nil)
                    }
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 400)
        .staysThroughQuit()
        .interactiveDismissDisabled(store.busy)
        .sheet(item: $review) { document in
            if let id = route.topicID {
                ContactDocumentReview(contactID: contactID, topicID: id, instance: instance,
                                      document: document, store: store, isDemo: isDemo)
            }
        }
        .alert("Remove This Topic?", isPresented: $confirmingRemoval) {
            Button("Cancel", role: .cancel) {}
            Button("Remove Topic", role: .destructive) {
                guard let id = route.topicID else { return }
                Task {
                    if await store.apply({ try await $0.removeContactTopic(contactID, topic: id) }) != nil { dismiss() }
                }
            }
        } message: {
            Text("This removes the note and the shared document copies from this contact.")
        }
    }

    private func save() async {
        if let id = route.topicID {
            let input = changes
            if input.name == nil && input.note == nil && input.documents == nil {
                dismiss()
                return
            }
            if await store.apply({ try await $0.editContactTopic(contactID, topic: id, changes: input) }) != nil {
                dismiss()
            }
        } else if await store.apply({ try await $0.addContactTopic(contactID, topic: fields.input) }) != nil {
            dismiss()
        }
    }
}

private struct ContactDocumentReview: View {
    let contactID: String
    let topicID: String
    let instance: String
    let document: ContactTopicDocument
    let store: ContactsStore
    let isDemo: Bool
    @State private var shared: ContactTopicDocumentReview?
    @State private var current: DocumentDetail?
    @State private var error: String?
    @State private var loading = true
    @State private var retry = 0
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                if let shared {
                    Section("Shared Version") {
                        Text("Shared \(shared.sharedAt.formatted(date: .abbreviated, time: .shortened))")
                            .foregroundStyle(Color.textSecondary)
                        Text(verbatim: shared.text).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                    }
                    .listRowBackground(Color.elevated)
                    Section("Current Version") {
                        if let text = shared.now {
                            Text(verbatim: text).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                        } else if shared.state == .missing {
                            Text("The document is missing.")
                        } else if shared.state == .current {
                            Text("The document matches the shared version.")
                        } else {
                            Text("The current version is unavailable.")
                        }
                    }
                    .listRowBackground(Color.elevated)
                }
                if loading { ProgressView("Loading versions…") }
                if let error {
                    Text(verbatim: error).foregroundStyle(Color.warning)
                    Button("Reload Versions") { retry += 1 }
                }
            }
            .settingsForm()
            .uxScreen("contact.document.review")
            .navigationTitle(document.path)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }.disabled(store.busy)
                }
                if !isDemo, let current {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Share This Version") { Task { await share(current) } }
                            .disabled(store.busy || loading || error != nil)
                    }
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 400)
        .interactiveDismissDisabled(store.busy)
        .task(id: retry) { await load() }
    }

    private func load() async {
        loading = true
        current = nil
        error = nil
        defer { loading = false }
        do {
            let version = try await store.client.contactTopicDocument(contactID, topic: topicID, path: document.path)
            shared = version
            // The review route can withhold the current text. Only use the docs route to confirm its SHA.
            if let text = version.now, version.state == .changed, !isDemo {
                current = try await store.reviewedVersion(instance: instance, path: document.path, shown: text)
                if current == nil {
                    error = String(localized: "The document changed while you were loading it. Reload both versions.")
                }
            }
        } catch {
            if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
        }
    }

    private func share(_ current: DocumentDetail) async {
        let contact = store.response?.contacts.first { $0.id == contactID }
        guard contact?.instance == instance,
              contact?.topics.first(where: { $0.id == topicID })?.documents.contains(where: { $0.path == document.path }) == true else {
            error = String(localized: "The contact or its document selection changed. Reopen this topic.")
            return
        }
        if await store.apply({
            try await $0.shareContactTopicDocument(contactID, topic: topicID, path: document.path, sha: current.sha)
        }) != nil {
            dismiss()
        } else {
            error = store.actionError
            store.actionError = nil
        }
    }
}

import SHAFTKit
import SwiftUI

struct ContactTopicFields {
    var name = ""
    var note = ""
    var documents: [ContactTopicInput.Document] = []

    init(_ topic: ContactTopic? = nil) {
        if let topic {
            name = topic.name
            note = topic.note
            documents = topic.documents.map { .init(path: $0.path, follow: $0.follow) }
        }
    }

    var trimmedName: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    var isValid: Bool { (1...60).contains(trimmedName.unicodeScalars.count) && note.unicodeScalars.count <= 4_000 }

    var input: ContactTopicInput { .init(name: trimmedName, note: note, documents: documents) }
}

struct ContactTopicTextFields: View {
    @Binding var fields: ContactTopicFields

    var body: some View {
        TextField("Name", text: $fields.name)
        TextField("Note", text: $fields.note, prompt: Text("What may be said, in your words"), axis: .vertical)
            .lineLimit(2...6)
        if fields.trimmedName.unicodeScalars.count > 60 {
            Text("Use up to 60 characters for the name.").foregroundStyle(Color.warning)
        }
        if fields.note.unicodeScalars.count > 4_000 {
            Text("Use up to 4,000 characters for the note.").foregroundStyle(Color.warning)
        }
    }
}

struct FirstContactTopic: View {
    @Binding var topic: ContactTopicFields?
    let instance: String
    let client: APIClient

    var body: some View {
        if let fields = Binding($topic) {
            Section("First Topic") {
                ContactTopicTextFields(fields: fields)
                Button("Skip First Topic") { topic = nil }
            }
            .listRowBackground(Color.elevated)
            ContactTopicDocuments(fields: fields.documents, instance: instance, client: client)
        } else {
            Section {
                Button("Add First Topic…") { topic = ContactTopicFields() }.disabled(instance.isEmpty)
            } footer: {
                Text("You can add a topic now or after connecting.").foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
        }
    }
}

struct ContactTopicsSubtitle: View {
    let contact: Contact

    var body: some View {
        let names = contact.topics.filter(\.on).map(\.name)
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s4) {
            Text(names.isEmpty ? String(localized: "No topics") : names.joined(separator: ", "))
                .foregroundStyle(Color.textSecondary)
            if contact.topics.contains(where: \.hasChangedDocuments) { ContactDocumentChangedMark() }
        }
        .font(.subheadline)
    }
}

struct ContactDocumentChangedMark: View {
    var body: some View {
        Label("Shared Document Changed", systemImage: "exclamationmark.triangle")
            .labelStyle(.iconOnly)
            .font(.footnote)
            .foregroundStyle(Color.warning)
    }
}

extension ContactTopic {
    var contentsLabel: String {
        let count = documents.count
        let hasNote = !note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return switch (count, hasNote) {
        case (0, false): String(localized: "No documents or note")
        case (0, true): String(localized: "A note")
        case (1, false): String(localized: "1 document")
        case (1, true): String(localized: "1 document, a note")
        case (_, false): String(localized: "\(count) documents")
        case (_, true): String(localized: "\(count) documents, a note")
        }
    }
}

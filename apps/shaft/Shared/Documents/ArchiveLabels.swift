import SHAFTKit
import SwiftUI

func archiveLabelTitle(_ kind: ArchiveLabelKind, plural: Bool = false) -> String {
    switch (kind, plural) {
    case (.collection, false): String(localized: "Collection", table: "DocumentArchive")
    case (.collection, true): String(localized: "Collections", table: "DocumentArchive")
    case (.tag, false): String(localized: "Tag", table: "DocumentArchive")
    case (.tag, true): String(localized: "Tags", table: "DocumentArchive")
    case (.person, false): String(localized: "Person", table: "DocumentArchive")
    case (.person, true): String(localized: "People", table: "DocumentArchive")
    case (.date, false): String(localized: "Date", table: "DocumentArchive")
    case (.date, true): String(localized: "Dates", table: "DocumentArchive")
    }
}

func archiveLabelNames(_ kind: ArchiveLabelKind, in documents: [ArchivedDocument]) -> [String] {
    var seen: Set<String> = []
    return documents.flatMap(\.labels).filter { $0.knownKind == kind }.map(\.name)
        .filter { seen.insert($0.folding(options: .caseInsensitive, locale: nil)).inserted }
        .sorted { $0.localizedStandardCompare($1) == .orderedAscending }
}

func archivePassage(_ passage: ArchiveFind.Passage) -> AttributedString {
    var match = AttributedString(passage.match)
    match.inlinePresentationIntent = .stronglyEmphasized
    return AttributedString(passage.before) + match + AttributedString(passage.after)
}

struct ArchiveLabelsBlock: View {
    let labels: [ArchiveLabel]
    let edit: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack {
                Text("Labels", tableName: "DocumentArchive").font(.headline)
                Spacer()
                Button(action: edit) { Text("Edit…", tableName: "DocumentArchive") }
            }
            ForEach(ArchiveLabelKind.allCases, id: \.self) { kind in
                let names = labels.filter { $0.knownKind == kind }.map(\.name)
                if !names.isEmpty {
                    LabeledContent(archiveLabelTitle(kind, plural: true)) {
                        Text(names.joined(separator: ", "))
                    }
                }
            }
        }
    }
}

struct ArchiveLabelsSheet: View {
    let client: APIClient
    let document: ArchivedDocument
    let changed: @MainActor ([ArchiveLabel]) async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var labels: [ArchiveLabelName]
    @State private var documents: [ArchivedDocument] = []
    @State private var kind = ArchiveLabelKind.collection
    @State private var name = ""
    @State private var saving = false
    @State private var problem: String?
    @State private var read = ReadState()

    init(client: APIClient, document: ArchivedDocument, changed: @escaping @MainActor ([ArchiveLabel]) async -> Void) {
        self.client = client
        self.document = document
        self.changed = changed
        _labels = State(initialValue: Self.knownLabels(document))
    }

    private var original: [ArchiveLabelName] { Self.knownLabels(document) }

    private var candidate: ArchiveLabelName? {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, kind != .date || ArchivePeriod(name) != nil,
              !contains(name, kind: kind) else { return nil }
        return ArchiveLabelName(kind: kind, name: name)
    }

    var body: some View {
        NavigationStack {
            Form {
                LoadWarnings(read.failure, retry: load)
                ForEach(ArchiveLabelKind.allCases, id: \.self) { kind in
                    let selected = labels.filter { $0.kind == kind }
                    if !selected.isEmpty {
                        Section {
                            ForEach(selected, id: \.self) { label in
                                HStack {
                                    Text(label.name)
                                    Spacer()
                                    Button {
                                        labels.removeAll { $0 == label }
                                    } label: { Image(systemName: "minus.circle") }
                                    .buttonStyle(.borderless)
                                    .accessibilityLabel(Text("Remove label \(label.name)", tableName: "DocumentArchive"))
                                }
                            }
                        } header: { Text(archiveLabelTitle(kind, plural: true)) }
                    }
                }
                Section {
                    Picker(selection: $kind) {
                        ForEach(ArchiveLabelKind.allCases, id: \.self) { kind in
                            Text(archiveLabelTitle(kind)).tag(kind)
                        }
                    } label: { Text("Label Type", tableName: "DocumentArchive") }
                    HStack {
                        TextField(text: $name, prompt: kind == .date
                                  ? Text("YYYY, YYYY-MM or YYYY-MM-DD", tableName: "DocumentArchive") : nil) {
                            Text("Label Name", tableName: "DocumentArchive")
                        }
                        .onSubmit(addCandidate)
                        Button(action: addCandidate) { Text("Add Label", tableName: "DocumentArchive") }
                            .disabled(candidate == nil)
                    }
                    let suggestions = archiveLabelNames(kind, in: documents).filter {
                        !contains($0, kind: kind) && (name.isEmpty || $0.localizedStandardContains(name))
                    }
                    if !suggestions.isEmpty {
                        Menu {
                            ForEach(suggestions, id: \.self) { suggestion in
                                Button(suggestion) { add(ArchiveLabelName(kind: kind, name: suggestion)) }
                            }
                        } label: { Text("Suggested Labels", tableName: "DocumentArchive") }
                    }
                }
            }
            .disabled(saving)
            .navigationTitle(Text("Edit Labels", tableName: "DocumentArchive"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Cancel", tableName: "DocumentArchive") }.disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(action: save) { Text("Save", tableName: "DocumentArchive") }
                        .disabled(saving || candidate == nil && Set(labels) == Set(original))
                }
            }
            .alert(Text("Couldn’t change the labels", tableName: "DocumentArchive"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
            } message: { Text(problem ?? "") }
        }
        .sheetFrame(minWidth: 480, minHeight: 420)
        .staysThroughQuit()
        .interactiveDismissDisabled(saving)
        .task { await load() }
    }

    private static func knownLabels(_ document: ArchivedDocument) -> [ArchiveLabelName] {
        var seen: Set<ArchiveLabelName> = []
        return document.labels.compactMap { label in
            label.knownKind.map { ArchiveLabelName(kind: $0, name: label.name) }
        }.filter { seen.insert($0).inserted }
    }

    private func contains(_ name: String, kind: ArchiveLabelKind) -> Bool {
        labels.contains { $0.kind == kind && $0.name.caseInsensitiveCompare(name) == .orderedSame }
    }

    private func addCandidate() {
        if let candidate { add(candidate) }
    }

    private func add(_ label: ArchiveLabelName) {
        labels.append(label)
        name = ""
    }

    private func load() async {
        do {
            documents = try await client.archive().documents
            read.succeed()
        } catch { read.fail(error) }
    }

    private func save() {
        guard !saving else { return }
        addCandidate()                                    // typed and not added yet
        let add = labels.filter { !original.contains($0) }
        let remove = original.filter { !labels.contains($0) }
        saving = true
        Task {
            defer { saving = false }
            do {
                let saved = try await client.labelArchiveDoc(document.id, add: add, remove: remove)
                await changed(saved)
                dismiss()
            } catch {
                problem = APIError.from(error)?.message
            }
        }
    }
}

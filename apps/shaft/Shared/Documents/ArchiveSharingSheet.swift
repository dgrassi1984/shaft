import SHAFTKit
import SwiftUI

enum ArchiveShareTarget: Identifiable {
    case whole
    case section(DocumentArchive.Section)

    var section: DocumentArchive.Section? {
        if case .section(let section) = self { return section }
        return nil
    }

    var id: String { section?.id ?? "all" }
}

struct ArchiveSharingSheet: View {
    let client: APIClient
    let target: ArchiveShareTarget
    let changed: @MainActor () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var people: [Person]?
    @State private var sectionTitle: String?
    @State private var documents: Int?
    @State private var keepsDocuments = false
    @State private var covers: [ArchiveAccess.Coverage]?
    @State private var read = ReadState()
    @State private var saving = false
    @State private var problem: String?

    private struct Person: Identifiable {
        let id: String
        var level: ArchiveLevel?
        var all: ArchiveLevel?
        var everything = false
        var available = true
    }

    var body: some View {
        NavigationStack {
            Form {
                LoadWarnings(read.failure, retry: load)
                if let people {
                    if target.section != nil, keepsDocuments { ArchiveKeptDocumentsNote() }
                    if people.isEmpty {
                        Text("No instances.", tableName: "DocumentArchive")
                    }
                    ForEach(people) { person in
                        VStack(alignment: .leading) {
                            if person.available {
                                ArchiveLevelPicker(title: person.id, level: person.level, instance: person.id,
                                                   wholeArchive: target.section == nil,
                                                   section: target.section.map { (sectionTitle ?? $0.title, documents) },
                                                   keepsDocuments: keepsDocuments,
                                                   covers: covers, everything: person.everything) {
                                    setLevel($0, everything: $1, for: person.id)
                                }
                                .disabled(!read.confirmed)
                            } else {
                                Text(person.id)
                                Text("Archive access cannot be read now.", tableName: "DocumentArchive")
                                    .foregroundStyle(Color.textSecondary)
                            }
                            if let section = target.section, let all = person.all,
                               section.private != true || person.everything {
                                archiveWholeAccess(all)
                            }
                        }
                    }
                    ArchiveAccessNotes()
                } else if read.isPending(hasRows: false) {
                    ProgressView()
                }
            }
            .disabled(saving)
            .navigationTitle(sectionTitle ?? target.section?.title ?? String(localized: "Whole archive", table: "DocumentArchive"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Done", tableName: "DocumentArchive") }
                        .disabled(saving)
                }
            }
            .alert(Text("Couldn’t change access", tableName: "DocumentArchive"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
            } message: {
                Text(problem ?? "")
            }
        }
        .sheetFrame(minWidth: 480, minHeight: 420)
        .interactiveDismissDisabled(saving)
        .task { await load() }
    }

    private func load() async {
        do {
            async let instances = client.instances()
            let listing = try await client.archive()
            let section = target.section.flatMap { target in listing.sections.first { $0.id == target.id } }
            if target.section != nil && section == nil {
                sectionIsGone()
                return
            }
            sectionTitle = section?.title
            documents = section.map { section in
                listing.documents.count { $0.section == section.id && $0.trashed == nil }
            }
            keepsDocuments = if let section {
                section.instance.flatMap { listing.folders[$0] }?.isEmpty == false
            } else {
                listing.folders.values.contains { !$0.isEmpty }
            }
            guard case .value(let roster, _) = try await instances else { return }
            let names = roster.instances.map(\.name) + (roster.paused ?? []).map(\.name)
            var coverage: [ArchiveAccess.Coverage]?
            if target.section == nil, let name = names.first {
                coverage = try await client.access(name).archive?.covers
            }
            var rows: [Person] = []
            for name in names {
                let whole = listing.readers?.first { $0.instance == name }
                let all = whole?.level
                let everything = whole?.everything == true
                let reader = section?.readers?.first { $0.instance == name }
                if let section, reader?.via == "all" {
                    // A stronger whole-archive grant can hide the direct grant in the section's reader list.
                    let access = try await client.access(name).archive
                    let level = access?.sections.first { $0.id == section.id }?.level
                    rows.append(Person(id: name, level: level, all: access?.all ?? all,
                                       everything: access?.everything ?? everything, available: access != nil))
                } else {
                    rows.append(Person(id: name, level: section == nil ? all : reader?.level, all: all,
                                       everything: everything))
                }
            }
            covers = coverage
            people = rows
            read.succeed()
        } catch {
            read.fail(error)
        }
    }

    private func sectionIsGone() {
        people = nil
        read.fail(String(localized: "This section is gone.", table: "DocumentArchive"))
    }

    private func setLevel(_ level: ArchiveLevel?, everything: Bool, for name: String) {
        guard !saving, read.confirmed else { return }
        saving = true
        Task {
            defer { saving = false }
            do {
                let fresh = try await client.grantAccess(name, .archive(section: target.section?.id, level: level,
                                                                       everything: everything))
                if let index = people?.firstIndex(where: { $0.id == name }) {
                    if let access = fresh.archive {
                        if let section = target.section {
                            guard let saved = access.sections.first(where: { $0.id == section.id }) else {
                                sectionIsGone()
                                await changed()
                                return
                            }
                            sectionTitle = saved.title
                            people?[index].level = saved.level
                        } else {
                            people?[index].level = access.all
                            covers = access.covers
                        }
                        people?[index].all = access.all
                        people?[index].everything = access.everything == true
                    } else {
                        people?[index].available = false
                    }
                }
                await changed()
            } catch {
                problem = APIError.from(error)?.message
                read.reset()
                await load()
            }
        }
    }
}

struct ArchiveMoveSheet: View {
    let client: APIClient
    let document: ArchivedDocument
    let moved: @MainActor () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var sections: [DocumentArchive.Section]?
    @State private var preview: ArchiveMovePreview?
    @State private var updated = false
    @State private var working = false
    /// The move itself is under way: a slow list can be left, this cannot.
    @State private var moving = false
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            List {
                if let problem {
                    Text(problem).foregroundStyle(Color.warning)
                }
                if let preview {
                    Text("Move “\(document.shownTitle)” to “\(preview.to)”?", tableName: "DocumentArchive")
                        .font(.headline)
                    if updated {
                        Text("The document or its access changed. Review the move again.", tableName: "DocumentArchive")
                            .foregroundStyle(Color.warning)
                    }
                    readerRows(preview.gains, title: Text("Will see it", tableName: "DocumentArchive"))
                    readerRows(preview.stays ?? [], title: Text("Will still see it", tableName: "DocumentArchive"))
                    readerRows(preview.loses, title: Text("Will no longer see it", tableName: "DocumentArchive"))
                    readerRows(preview.changes, title: Text("Access will change", tableName: "DocumentArchive"))
                    if preview.gains.isEmpty && preview.loses.isEmpty && preview.changes.isEmpty {
                        Text("Access stays the same.", tableName: "DocumentArchive")
                    }
                    if let writer = preview.keepsFile {
                        Text("\(writer) wrote this document and keeps its own file, including later changes to that file.",
                             tableName: "DocumentArchive")
                    }
                } else if let sections {
                    if sections.isEmpty {
                        Text("No other sections.", tableName: "DocumentArchive")
                    }
                    ForEach(sections) { section in
                        Button(section.title) {
                            run(reloadOnMissing: true) {
                                preview = try await client.archiveMovePreview(document.id, section: section.id)
                            }
                        }
                    }
                } else if !working {
                    Button { loadSections() } label: { Text("Try Again", tableName: "DocumentArchive") }
                }
                if working { ProgressView() }
            }
            .disabled(working)
            .navigationTitle(Text("Move to Section", tableName: "DocumentArchive"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Cancel", tableName: "DocumentArchive") }
                        .disabled(moving)
                }
                if let preview {
                    ToolbarItem(placement: .confirmationAction) {
                        Button { confirm(preview) } label: { Text("Move", tableName: "DocumentArchive") }
                            .disabled(working)
                    }
                }
            }
        }
        .sheetFrame(minWidth: 480, minHeight: 420)
        .interactiveDismissDisabled(moving)
        .task { loadSections() }
    }

    @ViewBuilder
    private func readerRows(_ readers: [ArchiveReader], title: Text) -> some View {
        if !readers.isEmpty {
            Section {
                ForEach(readers) { reader in
                    LabeledContent(reader.instance, value: ArchiveLevel.label(reader.level))
                }
            } header: { title }
        }
    }

    private func loadSections() {
        run { try await fetchSections() }
    }

    private func fetchSections() async throws {
        let listing = try await client.archive()
        let current = listing.documents.first { $0.id == document.id }?.section ?? document.section
        sections = listing.sections.filter { $0.id != current }
    }

    private func confirm(_ shown: ArchiveMovePreview) {
        run(reloadOnMissing: true) {
            moving = true
            defer { moving = false }
            // If fetching the replacement fails, the stale preview is no longer actionable.
            preview = nil
            updated = false
            if let fresh = try await client.confirmArchiveMove(document.id, preview: shown) {
                updated = true
                preview = fresh
            } else {
                await moved()
                dismiss()
            }
        }
    }

    private func run(reloadOnMissing: Bool = false, _ action: @escaping @MainActor () async throws -> Void) {
        guard !working else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do { try await action() }
            catch {
                let failure = APIError.from(error)
                problem = failure?.message
                if reloadOnMissing, failure?.status == 404 {
                    preview = nil
                    sections = nil
                    try? await fetchSections()
                }
            }
        }
    }
}

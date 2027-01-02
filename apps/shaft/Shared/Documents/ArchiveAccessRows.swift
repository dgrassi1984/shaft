import SHAFTKit
import SwiftUI

extension ArchiveLevel {
    static func label(_ level: ArchiveLevel?) -> String {
        switch level {
        case nil: String(localized: "Nothing", table: "DocumentArchive")
        case .read: String(localized: "Reads", table: "DocumentArchive")
        case .propose: String(localized: "Proposes", table: "DocumentArchive")
        case .write: String(localized: "Writes", table: "DocumentArchive")
        }
    }
}

struct ArchiveLevelPicker: View {
    let title: String
    let level: ArchiveLevel?
    let instance: String
    var wholeArchive = false
    /// The section asked about, and how many documents it has now.
    var section: (title: String, documents: Int?)?
    var keepsDocuments = false
    var covers: [ArchiveAccess.Coverage]?
    var everything = false
    /// The level, and whether what enters by itself is part of it: only once the operator was asked.
    let choose: (ArchiveLevel?, Bool) -> Void

    @State private var pending: ArchiveLevel?

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Picker(title, selection: Binding(get: { level }, set: select)) {
                Text(ArchiveLevel.label(nil)).tag(nil as ArchiveLevel?)
                ForEach(ArchiveLevel.allCases, id: \.self) { level in
                    Text(ArchiveLevel.label(level)).tag(Optional(level))
                }
            }
            if wholeArchive, covers != nil, let level, !everything {
                Text("Does not include what enters by itself", tableName: "DocumentArchive")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                Button { pending = level } label: { Text("Include…", tableName: "DocumentArchive") }
                    .buttonStyle(.bordered)
            }
        }
        .confirmationDialog(wholeArchive
                            ? Text("Give access to the whole archive?", tableName: "DocumentArchive")
                            : Text("Give access to this section?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { level in
            Button { choose(level, covers != nil) } label: { Text("Give Access", tableName: "DocumentArchive") }
        } message: { next in
            let label = ArchiveLevel.label(next)
            let lines = [
                String(localized: "\(instance): \(label)", table: "DocumentArchive"),
                wholeArchive ? wholeArchiveScope : sectionScope,
                (covers == nil && warnsAboutKeptDocuments(next))
                    ? String(localized: "New documents written by each section’s instance in its kept folders will be seen at once.",
                             table: "DocumentArchive") : nil
            ]
            Text(lines.compactMap { $0 }.joined(separator: "\n"))
        }
    }

    private func select(_ next: ArchiveLevel?) {
        guard pending == nil, next != level else { return }
        if let next, raisesLevel(next) {
            pending = next
        } else {
            choose(next, everything)
        }
    }

    private func warnsAboutKeptDocuments(_ next: ArchiveLevel) -> Bool {
        keepsDocuments && raisesLevel(next)
    }

    private func raisesLevel(_ next: ArchiveLevel) -> Bool {
        guard let level else { return true }
        return ArchiveLevel.allCases.drop(while: { $0 != level }).dropFirst().contains(next)
    }

    private var sectionScope: String? {
        guard let section else { return nil }
        guard let count = section.documents else {
            return String(localized: "Everything in “\(section.title)”, and what is added to it later.", table: "DocumentArchive")
        }
        return count == 1
            ? String(localized: "1 document in “\(section.title)”, and those added to it later.", table: "DocumentArchive")
            : String(localized: "\(count) documents in “\(section.title)”, and those added to it later.", table: "DocumentArchive")
    }

    private var wholeArchiveScope: String {
        guard let covers else {
            return String(localized: "This includes every section made later.", table: "DocumentArchive")
        }
        let names = covers.map { row in
            row.documents == 1
                ? String(localized: "\(row.instance) (1 document)", table: "DocumentArchive")
                : String(localized: "\(row.instance) (\(row.documents) documents)", table: "DocumentArchive")
        }.formatted(.list(type: .and))
        let count = covers.count
        let summary = count == 1
            ? String(localized: "1 instance: \(names)", table: "DocumentArchive")
            : String(localized: "\(count) instances: \(names)", table: "DocumentArchive")
        let scope = String(localized: "This includes documents from all instances, even instances and documents added later.",
                           table: "DocumentArchive")
        return covers.isEmpty ? scope : [summary, scope].joined(separator: "\n")
    }
}

struct ArchiveAccessNotes: View {
    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text("Taking access away does not undo what an instance already read.", tableName: "DocumentArchive")
            Text("Proposed changes wait for you. Writes apply when the archive’s version counts and the changes can be combined. Other changes wait for you.", tableName: "DocumentArchive")
            Text("After restoring a backup or folder, give access again.", tableName: "DocumentArchive")
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .fixedSize(horizontal: false, vertical: true)
    }
}

struct ArchiveAccessRows: View {
    let archive: ArchiveAccess
    let instance: String
    let setGrant: (AccessGrant) -> Void

    var body: some View {
        ArchiveLevelPicker(title: String(localized: "Whole archive", table: "DocumentArchive"), level: archive.all,
                           instance: instance, wholeArchive: true,
                           keepsDocuments: archive.sections.contains { $0.keeps?.isEmpty == false },
                           covers: archive.covers, everything: archive.everything == true) {
            setGrant(.archive(section: nil, level: $0, everything: $1))
        }
        ForEach(archive.sections) { section in
            VStack(alignment: .leading) {
                let keepsDocuments = section.keeps?.isEmpty == false
                ArchiveLevelPicker(title: section.title, level: section.level, instance: instance,
                                   section: (section.title, section.documents),
                                   keepsDocuments: keepsDocuments) {
                    setGrant(.archive(section: section.id, level: $0, everything: $1))
                }
                if let all = archive.all, section.private != true || archive.everything == true {
                    archiveWholeAccess(all)
                }
                if keepsDocuments { ArchiveKeptDocumentsNote() }
            }
        }
        ArchiveAccessNotes()
    }
}

struct ArchiveKeptDocumentsNote: View {
    var body: some View {
        Text("New documents enter this section by themselves, and are seen at once.", tableName: "DocumentArchive")
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

func archiveWholeAccess(_ level: ArchiveLevel) -> some View {
    let label = ArchiveLevel.label(level)
    return Text("Through the whole archive: \(label)", tableName: "DocumentArchive")
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
}

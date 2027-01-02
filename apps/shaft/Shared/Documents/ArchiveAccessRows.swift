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
    var keepsDocuments = false
    let choose: (ArchiveLevel?) -> Void

    @State private var pending: ArchiveLevel?

    var body: some View {
        Picker(title, selection: Binding(get: { level }, set: select)) {
            Text(ArchiveLevel.label(nil)).tag(nil as ArchiveLevel?)
            ForEach(ArchiveLevel.allCases, id: \.self) { level in
                Text(ArchiveLevel.label(level)).tag(Optional(level))
            }
        }
        .confirmationDialog(wholeArchive
                            ? Text("Give access to the whole archive?", tableName: "DocumentArchive")
                            : Text("Give access to this section?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { level in
            Button { choose(level) } label: { Text("Give Access", tableName: "DocumentArchive") }
        } message: { next in
            let label = ArchiveLevel.label(next)
            let lines = [
                String(localized: "\(instance): \(label)", table: "DocumentArchive"),
                wholeArchive ? String(localized: "This includes every section made later.", table: "DocumentArchive") : nil,
                warnsAboutKeptDocuments(next)
                    ? String(localized: "New documents written by each section’s instance in its kept folders will be seen at once.",
                             table: "DocumentArchive") : nil
            ]
            Text(lines.compactMap { $0 }.joined(separator: "\n"))
        }
    }

    private func select(_ next: ArchiveLevel?) {
        guard pending == nil, next != level else { return }
        if let next, wholeArchive || warnsAboutKeptDocuments(next) {
            pending = next
        } else {
            choose(next)
        }
    }

    private func warnsAboutKeptDocuments(_ next: ArchiveLevel) -> Bool {
        guard keepsDocuments else { return false }
        guard let level else { return true }
        return ArchiveLevel.allCases.drop(while: { $0 != level }).dropFirst().contains(next)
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
                           keepsDocuments: archive.sections.contains { $0.keeps?.isEmpty == false }) {
            setGrant(.archive(section: nil, level: $0))
        }
        ForEach(archive.sections) { section in
            VStack(alignment: .leading) {
                let keepsDocuments = section.keeps?.isEmpty == false
                ArchiveLevelPicker(title: section.title, level: section.level, instance: instance,
                                   keepsDocuments: keepsDocuments) {
                    setGrant(.archive(section: section.id, level: $0))
                }
                if let all = archive.all {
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

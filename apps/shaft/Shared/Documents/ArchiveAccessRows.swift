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
    var wholeArchive = false
    let choose: (ArchiveLevel?) -> Void

    @State private var pending: ArchiveLevel?

    var body: some View {
        Picker(title, selection: Binding(get: { level }, set: select)) {
            Text(ArchiveLevel.label(nil)).tag(nil as ArchiveLevel?)
            ForEach(ArchiveLevel.allCases, id: \.self) { level in
                Text(ArchiveLevel.label(level)).tag(Optional(level))
            }
        }
        .confirmationDialog(Text("Give access to the whole archive?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { level in
            Button { choose(level) } label: { Text("Give Access", tableName: "DocumentArchive") }
        } message: { _ in
            Text("This includes every section made later.", tableName: "DocumentArchive")
        }
    }

    private func select(_ next: ArchiveLevel?) {
        guard next != level else { return }
        if wholeArchive, let next {
            pending = next
        } else {
            choose(next)
        }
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
    let setGrant: (AccessGrant) -> Void

    var body: some View {
        ArchiveLevelPicker(title: String(localized: "Whole archive", table: "DocumentArchive"), level: archive.all,
                           wholeArchive: true) { setGrant(.archive(section: nil, level: $0)) }
        ForEach(archive.sections) { section in
            VStack(alignment: .leading) {
                ArchiveLevelPicker(title: section.title, level: section.level) {
                    setGrant(.archive(section: section.id, level: $0))
                }
                if let all = archive.all {
                    archiveWholeAccess(all)
                }
            }
        }
        ArchiveAccessNotes()
    }
}

func archiveWholeAccess(_ level: ArchiveLevel) -> some View {
    let label = ArchiveLevel.label(level)
    return Text("Through the whole archive: \(label)", tableName: "DocumentArchive")
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
}

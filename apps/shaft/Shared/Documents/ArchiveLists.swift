import SHAFTKit
import SwiftUI

struct ArchiveLists: View {
    let route: ArchiveRoute
    let browser: ArchiveBrowser
    let archive: DocumentArchive
    let revision: Int
    let client: APIClient
    let refresh: @MainActor () async -> Void
    let renameTopic: (String?) -> Void

    @Environment(\.calendar) private var calendar
    @Environment(\.archivePages) private var pages
    @State private var filters = ArchiveBrowser.Filters()
    @State private var selectedTag: String?
    @State private var months: [ArchiveBrowser.Group<Date>] = []
    @State private var editingPeriod = false
    @State private var periodName = ""
    @State private var renamingLabel = false
    @State private var labelToRename: ArchiveLabelName?
    @State private var labelName = ""
    @State private var labelToDelete: ArchiveLabelName?
    @State private var changingLabel = false
    @State private var labelProblem: String?

    private struct ListRequest: Equatable {
        let revision: Int
        let filters: ArchiveBrowser.Filters
        let selectedTag: String?
        let calendar: Calendar
    }

    private var topic: ArchiveBrowser.Topic? {
        switch route {
        case .topic(let key): .named(key)
        case .folder(let key): .folder(key)
        case .other: .other
        default: nil
        }
    }

    private var activeTag: String? {
        guard let topic, let selectedTag, browser.tags(in: topic).contains(selectedTag) else { return nil }
        return selectedTag
    }

    private var topicName: String? { browser.topics.first { $0.id == topic }?.name }

    private var title: String {
        switch route {
        case .topic(let key): topicName ?? key
        case .folder(let key): archiveFolderTitle(key, in: browser)
        case .other: String(localized: "Other", table: "DocumentArchive")
        case .working: String(localized: "Instances’ working notes", table: "DocumentArchive")
        default: String(localized: "All Documents", table: "DocumentArchive")
        }
    }

    private var count: Int {
        if route == .working { return browser.workingCount }
        return months.reduce(0) { $0 + $1.documents.count }
    }

    var body: some View {
        archiveScroll {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(title).archiveHeading()
                archiveDocumentCount(count).foregroundStyle(Color.textSecondary)
            }
            if let topic {
                let tags = browser.tags(in: topic)
                if !tags.isEmpty { tagChips(tags) }
            }
            if route == .working {
                ForEach(browser.working) { group in
                    groupHeading(Text(group.id))
                    ArchiveDocumentRows(documents: group.documents)
                }
                if browser.working.isEmpty {
                    Text("No working notes.", tableName: "DocumentArchive").foregroundStyle(Color.textSecondary)
                }
            } else {
                ForEach(months) { group in
                    groupHeading(Text(group.id, format: monthFormat(group.id)))
                    ArchiveDocumentRows(documents: group.documents)
                }
                if months.isEmpty {
                    Text("No matching documents.", tableName: "DocumentArchive").foregroundStyle(Color.textSecondary)
                }
            }
        }
        .refreshable { await refresh() }
        .modifier(ArchivePageTitle {
            if route == .all {
                filterMenu
            } else if case .topic = route {
                #if os(macOS)
                Button { pages?.search() } label: {
                    Label { Text("Search archive", tableName: "DocumentArchive") } icon: { Image(systemName: "magnifyingglass") }
                        .labelStyle(.iconOnly)
                }
                .keyboardShortcut("f")
                #endif
                if let topicName, archive.canSort {
                    archiveMenu {
                        Button { beginRename(ArchiveLabelName(kind: .topic, name: topicName)) } label: {
                            Text("Rename Topic…", tableName: "DocumentArchive")
                        }
                        Button(role: .destructive) { labelToDelete = ArchiveLabelName(kind: .topic, name: topicName) } label: {
                            Text("Remove Topic…", tableName: "DocumentArchive")
                        }
                    }
                    .disabled(changingLabel)
                }
            }
        })
        .onChange(of: ListRequest(revision: revision, filters: filters, selectedTag: activeTag, calendar: calendar),
                  initial: true) {
            updateMonths()
        }
        .alert(Text("Filter by Period", tableName: "DocumentArchive"), isPresented: $editingPeriod) {
            TextField(text: $periodName) { Text("YYYY, YYYY-MM or YYYY-MM-DD", tableName: "DocumentArchive") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
            Button {
                if let enteredPeriod { filters.period = .chosen(enteredPeriod) }
            } label: { Text("Apply", tableName: "DocumentArchive") }
            .disabled(enteredPeriod == nil)
        } message: { Text("Enter a year, month or day.", tableName: "DocumentArchive") }
        .alert(labelToRename?.kind == .topic ? Text("Rename Topic", tableName: "DocumentArchive")
                                             : Text("Rename Label", tableName: "DocumentArchive"),
               isPresented: $renamingLabel) {
            TextField(text: $labelName) { Text("Label Name", tableName: "DocumentArchive") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
            Button {
                if let labelToRename { changeLabel(labelToRename, to: trimmedLabel) }
            } label: { Text("Save", tableName: "DocumentArchive") }
            .disabled(trimmedLabel.isEmpty)
        }
        .confirmationDialog(labelToDelete?.kind == .topic ? Text("Remove Topic?", tableName: "DocumentArchive")
                                                          : Text("Delete Label?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { labelToDelete != nil }, set: { if !$0 { labelToDelete = nil } }),
                            titleVisibility: .visible, presenting: labelToDelete) { label in
            Button(role: .destructive) { changeLabel(label, to: nil) } label: {
                if label.kind == .topic { Text("Remove Topic", tableName: "DocumentArchive") }
                else { Text("Delete Label", tableName: "DocumentArchive") }
            }
        } message: { label in
            Text("“\(label.name)” will be removed from all documents. The documents will not be deleted.", tableName: "DocumentArchive")
        }
        .alert(Text("Couldn’t change the label", tableName: "DocumentArchive"),
               isPresented: Binding(get: { labelProblem != nil }, set: { if !$0 { labelProblem = nil } })) {
            Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
        } message: { Text(labelProblem ?? "") }
    }

    private func updateMonths() {
        if let topic {
            months = browser.months(in: topic, tag: activeTag, calendar: calendar)
        } else if route == .all {
            months = ArchiveBrowser.months(browser.filtered(filters, now: .now, calendar: calendar), calendar: calendar)
        }
    }

    private func monthFormat(_ date: Date) -> Date.FormatStyle {
        let format = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).month(.wide)
        return calendar.component(.year, from: date) != calendar.component(.year, from: .now)
            ? format.year() : format
    }

    private func groupHeading(_ text: Text) -> some View {
        text.font(.subheadline.weight(.semibold))
            .foregroundStyle(Color.textSecondary)
            .accessibilityAddTraits(.isHeader)
            .padding(.top, Design.Space.s12)
    }

    private func tagChips(_ tags: [String]) -> some View {
        FlowLayout {
            tagChip(Text("All", tableName: "DocumentArchive"), tag: nil)
            ForEach(tags, id: \.self) { tag in tagChip(Text(tag), tag: tag) }
        }
        .padding(.top, Design.Space.s8)
    }

    private func tagChip(_ title: Text, tag: String?) -> some View {
        let selected = activeTag == tag
        return Button { selectedTag = tag } label: {
            title
                .font(.subheadline)
                .padding(.horizontal, Design.Space.s12)
                .padding(.vertical, Design.Space.s8)
                .foregroundStyle(selected ? Color.onAccent : Color.textPrimary)
                .background(selected ? Color.brand : Color.hairline.opacity(0.55), in: Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var enteredPeriod: ArchivePeriod? { ArchivePeriod(periodName.trimmingCharacters(in: .whitespacesAndNewlines)) }
    private var trimmedLabel: String { labelName.trimmingCharacters(in: .whitespacesAndNewlines) }

    private var filterMenu: some View {
        Menu {
            if archive.canSort {
                Picker(selection: $filters.topic) {
                    Text("Any", tableName: "DocumentArchive").tag(nil as ArchiveBrowser.Topic?)
                    ForEach(browser.topics) { topic in
                        if let name = topic.name { Text(name).tag(Optional(topic.id)) }
                    }
                    if !browser.other.isEmpty {
                        Text("Other", tableName: "DocumentArchive").tag(Optional(ArchiveBrowser.Topic.other))
                    }
                } label: { Text("Topic", tableName: "DocumentArchive") }
            }
            Picker(selection: $filters.instance) {
                Text("Any", tableName: "DocumentArchive").tag(nil as String?)
                ForEach(browser.instances, id: \.self) { name in Text(name).tag(Optional(name)) }
            } label: { Text("Instance", tableName: "DocumentArchive") }
            periodMenu
            if archive.canLabel {
                labelFilter(.collection, selection: $filters.labels.collection)
                labelFilter(.tag, selection: $filters.labels.tag)
                labelFilter(.person, selection: $filters.labels.person)
            }
            Divider()
            Button { filters = ArchiveBrowser.Filters() } label: { Text("Clear Filters", tableName: "DocumentArchive") }
                .disabled(filters == ArchiveBrowser.Filters())
        } label: {
            Label { Text("Filters", tableName: "DocumentArchive") } icon: {
                Image(systemName: filters == ArchiveBrowser.Filters()
                      ? "line.3.horizontal.decrease" : "line.3.horizontal.decrease.circle.fill")
            }
        }
        .disabled(changingLabel)
    }

    private var periodMenu: some View {
        Menu {
            Picker(selection: $filters.period) {
                Text("Any Period", tableName: "DocumentArchive").tag(nil as ArchiveBrowser.Filters.Period?)
                Text("This Week", tableName: "DocumentArchive").tag(Optional(ArchiveBrowser.Filters.Period.week))
                Text("This Month", tableName: "DocumentArchive").tag(Optional(ArchiveBrowser.Filters.Period.month))
                Text("This Year", tableName: "DocumentArchive").tag(Optional(ArchiveBrowser.Filters.Period.year))
                if case .chosen(let period)? = filters.period {
                    Text(period.name).tag(Optional(ArchiveBrowser.Filters.Period.chosen(period)))
                }
            } label: { Text("Period", tableName: "DocumentArchive") }
            Button {
                if case .chosen(let period)? = filters.period { periodName = period.name }
                else { periodName = "" }
                editingPeriod = true
            } label: { Text("Choose Period…", tableName: "DocumentArchive") }
        } label: { Text("Period", tableName: "DocumentArchive") }
    }

    private func labelFilter(_ kind: ArchiveLabelKind, selection: Binding<String?>) -> some View {
        let names = browser.labels[kind] ?? []
        return Menu {
            Picker(selection: selection) {
                Text("Any", tableName: "DocumentArchive").tag(nil as String?)
                ForEach(names, id: \.self) { name in Text(name).tag(Optional(name)) }
            } label: { Text(archiveLabelTitle(kind)) }
            if !names.isEmpty {
                Menu {
                    ForEach(names, id: \.self) { name in
                        Menu(name) {
                            Button { beginRename(ArchiveLabelName(kind: kind, name: name)) } label: {
                                Text("Rename…", tableName: "DocumentArchive")
                            }
                            Button(role: .destructive) {
                                labelToDelete = ArchiveLabelName(kind: kind, name: name)
                            } label: { Text("Delete…", tableName: "DocumentArchive") }
                        }
                    }
                } label: { Text("Manage Labels", tableName: "DocumentArchive") }
            }
        } label: { Text(archiveLabelTitle(kind)) }
    }

    private func beginRename(_ label: ArchiveLabelName) {
        labelToRename = label
        labelName = label.name
        renamingLabel = true
    }

    private func changeLabel(_ label: ArchiveLabelName, to name: String?) {
        guard !changingLabel else { return }
        changingLabel = true
        Task {
            defer { changingLabel = false }
            do {
                _ = try await client.renameArchiveLabel(label, to: name)
                switch label.kind {
                case .collection where filters.labels.collection?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.labels.collection = name
                case .tag where filters.labels.tag?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.labels.tag = name
                case .person where filters.labels.person?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.labels.person = name
                default: break
                }
                if label.kind == .topic { renameTopic(name) }     // first: a page of the old name closes
                await refresh()
            } catch {
                labelProblem = APIError.from(error)?.message
            }
        }
    }
}

struct ArchiveDocumentRows: View {
    let documents: [ArchivedDocument]
    var recent = false
    var passages: [String: [ArchiveFind.Passage]] = [:]

    var body: some View {
        ForEach(documents) { doc in
            ArchivePageLink(route: .document(doc.id)) {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    ArchiveDocumentSummary(document: doc)
                    if recent {
                        archiveRecentMetadata(doc)
                    } else {
                        let day = archiveDay(doc.at, calendar: .current)
                        let origin = String(localized: "from \(doc.instance)", table: "DocumentArchive")
                        Text(verbatim: "\(day) · \(origin)").font(.footnote).foregroundStyle(Color.textTertiary)
                    }
                    // A first heading found again says only what the title above it does.
                    if let matches = passages[doc.id]?.filter({
                        ($0.before + $0.match + $0.after).trimmingCharacters(in: .whitespacesAndNewlines) != doc.shownTitle
                    }) {
                        ForEach(matches.indices, id: \.self) { index in
                            Text(archivePassage(matches[index])).font(.footnote).foregroundStyle(Color.textSecondary)
                        }
                    }
                }
                .padding(.vertical, Design.Space.s4)
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
            }
            Divider().overlay(Color.hairline)
        }
    }
}

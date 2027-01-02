import SHAFTKit
import SwiftUI

struct ArchiveHome<Actions: View>: View {
    let client: APIClient
    let archive: DocumentArchive?
    let browser: ArchiveBrowser?
    let read: ReadState
    let turn: Int
    let pass: Int
    let searchFocus: Int
    let preparingExport: Bool
    let refresh: @MainActor () async -> Void
    /// Beside the title, where there is no bar above it to hold them.
    @ViewBuilder let actions: () -> Actions

    @Environment(\.archiveVisible) private var visible
    @Environment(\.pageChrome) private var chrome
    @Environment(\.dynamicTypeSize) private var textSize
    @FocusState private var searching: Bool
    @ScaledMetric(relativeTo: .body) private var cardHeight: CGFloat = 142
    @State private var width: CGFloat = 0
    @State private var query = ""
    @State private var result: ArchiveBrowser.Search?
    @State private var resultTerm = ""
    @State private var resultTurn = -1
    @State private var retry = 0
    @State private var failedFind = false
    @State private var intake: ArchiveIntake?

    private struct FindRequest: Equatable {
        let term: String
        let turn: Int
        let visible: Bool
        let retry: Int
    }

    private var active: Bool { visible && chrome != .hidden }
    private var term: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var prompt: Text { Text("Search for a document or a word", tableName: "DocumentArchive") }

    var body: some View {
        archiveScroll {
            HStack {
                Text("Archive", tableName: "DocumentArchive").archiveHeading()
                Spacer(minLength: Design.Space.s12)
                if active { actions().buttonStyle(.borderless) }
            }
            searchField.onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
            LoadWarnings(read.failure, retry: refresh)
            if preparingExport {
                DocumentStatus(text: String(localized: "Preparing the archive…", table: "DocumentArchive"),
                               color: Color.textSecondary)
            }
            if let browser {
                if term.isEmpty {
                    overview(browser)
                } else {
                    results
                }
            } else if read.isPending(hasRows: false) {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .refreshable { await refresh() }
        .task(id: FindRequest(term: term, turn: turn, visible: active, retry: retry)) {
            if active { await find(term) }
        }
        .onChange(of: pass) { if failedFind { retry += 1 } }
        .task(id: active ? pass : -1) {
            guard active, archive?.canLeaveOut == true,
                  intake == nil || intake?.filling != nil || (browser?.waiting ?? 0) > 0, let fresh = try? await client.archiveIntake(), !Task.isCancelled else { return }
            intake = fresh
        }
        .onChange(of: searchFocus) { searching = true }
        .onChange(of: active) { if !active { searching = false } }
        #if os(macOS)
        .background {
            if active {
                Button("") { searching = true }
                    .keyboardShortcut("f")
                    .opacity(0)
                    .accessibilityHidden(true)
            }
        }
        #endif
    }

    private var searchField: some View {
        HStack(spacing: Design.Space.s12) {
            Image(systemName: "magnifyingglass").foregroundStyle(Color.textTertiary).accessibilityHidden(true)
            TextField(text: $query, prompt: prompt) { prompt }
                .textFieldStyle(.plain)
                .focused($searching)
            if !query.isEmpty {
                Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.borderless)
                    .accessibilityLabel(Text("Clear Search", tableName: "DocumentArchive"))
            }
        }
        .padding(Design.Space.s16)
        .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
        .overlay {
            RoundedRectangle(cornerRadius: Design.Radius.card).strokeBorder(Color.hairline)
                .allowsHitTesting(false)
        }
    }

    @ViewBuilder
    private func overview(_ browser: ArchiveBrowser) -> some View {
        if let filling = intake?.filling { ArchiveFillingCard(filling: filling, lowSpace: intake?.lowSpace == true,
                                                                  held: intake?.sorting?.held.isEmpty == false) }
        if browser.recent.isEmpty && browser.workingCount == 0 {
            if intake?.filling == nil { Text("No documents in the archive yet.", tableName: "DocumentArchive").foregroundStyle(Color.textSecondary) }
        } else {
            if !browser.recent.isEmpty {
                HStack {
                    Text("Recent", tableName: "DocumentArchive").archiveSectionHeading()
                    Spacer()
                    ArchivePageLink(route: .all) { Text("See all", tableName: "DocumentArchive") }
                        .foregroundStyle(Color.brand)
                }
                .padding(.top, Design.Space.s12)
                recent(browser.recent)
            }
            if archive?.canSort == true {
                if !browser.topics.isEmpty || !browser.other.isEmpty {
                    if !browser.topics.isEmpty {
                        Text("Topics", tableName: "DocumentArchive").archiveSectionHeading()
                            .padding(.top, Design.Space.s12)
                    }
                    tiles {
                        ForEach(browser.topics) { topic in
                            if case .named(let key) = topic.id, let name = topic.name {
                                topicTile(Text(name), count: topic.count, route: .topic(key))
                            }
                        }
                        if !browser.other.isEmpty {
                            topicTile(Text("Other", tableName: "DocumentArchive"), count: browser.other.count, route: .other)
                        }
                    }
                }
            }
            if !browser.folders.isEmpty {
                Text("Folders", tableName: "DocumentArchive").archiveSectionHeading()
                    .padding(.top, Design.Space.s12)
                tiles {
                    ForEach(browser.folders) { folder in
                        if case .folder(let key) = folder.id {
                            topicTile(Text(archiveFolderTitle(key, in: browser)), count: folder.count, route: .folder(key))
                        }
                    }
                }
            }
            if archive?.canSort == true {
                if browser.waiting > 0, intake?.filling == nil { archiveSortingCount(browser.waiting).font(.footnote).foregroundStyle(Color.textSecondary) }
                Divider().overlay(Color.hairline)
                ArchivePageLink(route: .working) {
                    HStack {
                        Text("Instances’ working notes", tableName: "DocumentArchive")
                        Spacer(minLength: Design.Space.s12)
                        Text(browser.workingCount, format: .number)
                        Image(systemName: "chevron.forward").accessibilityHidden(true)
                    }
                    .foregroundStyle(Color.textSecondary)
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    @ViewBuilder
    private func recent(_ documents: [ArchivedDocument]) -> some View {
        // One card to a row would push the topics off the screen.
        if narrow {
            ArchiveDocumentRows(documents: Array(documents.prefix(3)), recent: true)
        } else {
            recentCards(documents)
        }
    }

    private func recentCards(_ documents: [ArchivedDocument]) -> some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: cardWidth),
                                     spacing: Design.Space.s12)], spacing: Design.Space.s12) {
            ForEach(documents) { doc in
                ArchivePageLink(route: .document(doc.id)) {
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        ArchiveDocumentSummary(document: doc, card: true)
                        Spacer(minLength: 0)
                        archiveRecentMetadata(doc)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(Design.Space.s16)
                    .frame(minHeight: documents.contains { $0.about?.isEmpty == false } ? cardHeight : cardHeight * 0.7)
                    .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
                    .overlay {
                        RoundedRectangle(cornerRadius: Design.Radius.card).strokeBorder(Color.hairline)
                            .allowsHitTesting(false)
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    private func tiles<Tiles: View>(@ViewBuilder _ contents: () -> Tiles) -> some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: textSize.isAccessibilitySize ? 210 : (width >= 700 ? 185 : 132)),
                                     spacing: Design.Space.s12)], spacing: Design.Space.s12, content: contents)
    }

    private var cardWidth: CGFloat { textSize.isAccessibilitySize ? 310 : 235 }

    private var narrow: Bool {
        #if os(iOS)
        if UIDevice.current.userInterfaceIdiom == .phone { return true }
        #endif
        return width > 0 && width < 2 * cardWidth + Design.Space.s12
    }

    private func topicTile(_ title: Text, count: Int, route: ArchiveRoute) -> some View {
        ArchivePageLink(route: route) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                title.font(.headline).foregroundStyle(Color.textPrimary)
                archiveDocumentCount(count).font(.subheadline).foregroundStyle(Color.textSecondary)
            }
            .padding(Design.Space.s16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.hairline.opacity(0.55), in: .rect(cornerRadius: Design.Radius.card))
            .accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder
    private var results: some View {
        if resultTerm == term, let result {
            if failedFind {
                Text("Couldn’t search document text.", tableName: "DocumentArchive")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
            if result.documents.isEmpty && result.working.isEmpty {
                Text("No matching documents.", tableName: "DocumentArchive").foregroundStyle(Color.textSecondary)
            }
            ArchiveDocumentRows(documents: result.documents, passages: result.passages)
            if !result.working.isEmpty {
                Text("Instances’ working notes", tableName: "DocumentArchive").archiveSectionHeading()
                ArchiveDocumentRows(documents: result.working, passages: result.passages)
            }
        }
    }

    private func find(_ term: String) async {
        guard !Task.isCancelled, let browser, !term.isEmpty else { return }
        if resultTerm != term || resultTurn != turn {
            result = browser.search(term, text: nil)
            resultTerm = term
            resultTurn = turn
        }
        failedFind = false
        guard archive?.canLabel == true else { return }
        do {
            try await Task.sleep(for: .milliseconds(300))
            let found = try await client.findArchive(term)
            guard !Task.isCancelled else { return }
            result = browser.search(term, text: found)
        } catch {
            guard !Task.isCancelled else { return }
            failedFind = true
        }
    }
}

/// While the archive fills for the first time: what goes on, how much is left, and that it needs nobody.
private struct ArchiveFillingCard: View {
    let filling: ArchiveIntake.Filling
    let lowSpace: Bool
    let held: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            (filling.step == .entering ? Text("Gathering your documents", tableName: "DocumentArchive")
                                       : Text("Putting your documents in order", tableName: "DocumentArchive"))
                .font(.headline)
                .foregroundStyle(Color.textPrimary)
            ProgressView(value: Double(filling.done), total: Double(filling.total))
                .progressViewStyle(.linear)
                .tint(Color.brand)
                .accessibilityHidden(true)
            progress.font(.subheadline).foregroundStyle(Color.textSecondary)
            note.font(.subheadline).foregroundStyle(Color.textSecondary)
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(Design.Space.s16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.hairline.opacity(0.55), in: .rect(cornerRadius: Design.Radius.card))
        .accessibilityElement(children: .combine)
    }

    private var progress: Text {
        let done = String(localized: "\(filling.done) of \(filling.total)", table: "DocumentArchive")
        return Text(verbatim: left.map { "\(done) · \($0)" } ?? done)
    }

    private var left: String? {
        guard let minutes = filling.minutes else { return nil }
        if minutes < 60 { return String(localized: "less than an hour left", table: "DocumentArchive") }
        let hours = Int((Double(minutes) / 60).rounded())
        if hours < 36 { return String(localized: "about \(hours) hours left", table: "DocumentArchive") }
        return String(localized: "about \(Int((Double(hours) / 24).rounded())) days left", table: "DocumentArchive")
    }

    private var note: Text {
        if lowSpace {
            return Text("Less than 10 GB is free on the server’s disk. New documents wait until there is more room.",
                        tableName: "DocumentArchive")
        }
        if held && filling.step == .sorting && filling.minutes == nil {
            return Text("Some wait for their instance’s model. “What Enters the Archive”, in the menu, says why. You can already search and read all of them.",
                        tableName: "DocumentArchive")
        }
        return Text("It goes on by itself, a little at a time, and there is nothing for you to do. You can already search and read what is here.",
                    tableName: "DocumentArchive")
    }
}

@MainActor
func archiveScroll<Contents: View>(@ViewBuilder _ contents: () -> Contents) -> some View {
    ScrollView {
        LazyVStack(alignment: .leading, spacing: Design.Space.s12, content: contents)
            .padding(.vertical, Design.Space.s12)
            .frame(maxWidth: 860, alignment: .leading)
            .padding(.horizontal, Design.Space.gutter)
            .frame(maxWidth: .infinity)
    }
    .frame(maxWidth: .infinity, maxHeight: .infinity)
}

extension Text {
    func archiveHeading() -> some View {
        font(.largeTitle.bold()).foregroundStyle(Color.textPrimary).accessibilityAddTraits(.isHeader)
    }

    func archiveSectionHeading() -> some View {
        font(.title3.bold()).foregroundStyle(Color.textPrimary).accessibilityAddTraits(.isHeader)
    }
}

func archiveFolderTitle(_ key: String, in browser: ArchiveBrowser?) -> String {
    key.isEmpty ? String(localized: "Without a folder", table: "DocumentArchive")
                : browser?.folders.first { $0.id == .folder(key) }?.name ?? key
}

func archiveDocumentCount(_ count: Int) -> Text {
    Text("\(count) documents", tableName: "DocumentArchive")
}

func archiveSortingCount(_ count: Int) -> Text {
    Text("\(count) documents still to be sorted", tableName: "DocumentArchive")
}

func archiveDay(_ date: Date, calendar: Calendar) -> String {
    if calendar.isDateInToday(date) { return String(localized: "today", table: "DocumentArchive") }
    if calendar.isDateInYesterday(date) { return String(localized: "yesterday", table: "DocumentArchive") }
    let day = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).day().month(.wide)
    return date.formatted(calendar.isDate(date, equalTo: .now, toGranularity: .year) ? day : day.year())
}

struct ArchiveDocumentSummary: View {
    let document: ArchivedDocument
    var card = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(document.shownTitle).font(.headline).foregroundStyle(Color.textPrimary).lineLimit(card ? 2 : nil)
            if let about = document.about, !about.isEmpty {
                Text(about).font(.subheadline).foregroundStyle(Color.textSecondary).lineLimit(2)
            }
        }
    }
}

func archiveRecentMetadata(_ doc: ArchivedDocument) -> some View {
    let day = archiveDay(doc.at, calendar: .current)
    return HStack(spacing: Design.Space.s4) {
        if let topic = doc.topic {
            Text(topic).foregroundStyle(Color.brand)
            Text(verbatim: "·").accessibilityHidden(true)
        }
        Text(day)
    }
    .font(.footnote)
    .foregroundStyle(Color.textSecondary)
}

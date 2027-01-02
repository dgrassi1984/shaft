import SHAFTKit
import SwiftUI

enum ArchiveLayout {
    /// Over another page, on one document.
    case sheet
    /// The main window's detail pane (Mac, iPad): the list beside the document.
    case pane
    /// A phone's navigation stack: the list, and a document pushed over it.
    case stack
}

/// The archive's row in the sidebar.
struct ArchiveRow: View {
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            Label { Text("Archive", tableName: "DocumentArchive") } icon: { Image(systemName: "archivebox") }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct DocumentArchiveScreen: View {
    let client: APIClient
    let layout: ArchiveLayout
    let open: (SidebarPin) -> Void
    let file: ArchiveFilePage?

    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    /// The pane is too narrow for two columns: the document takes the list's place.
    @State private var narrow = false
    @Environment(\.dismiss) private var dismiss
    @State private var path: [ArchiveRoute]
    @State private var archive: DocumentArchive?
    @State private var query = ""
    @State private var filters = ArchiveFilters()
    @State private var timeline = false
    @State private var found: (term: String, result: ArchiveFind)?
    @State private var failedFind: String?
    @State private var editingPeriod = false
    @State private var periodName = ""
    @State private var renamingLabel = false
    @State private var labelToRename: ArchiveLabelName?
    @State private var labelName = ""
    @State private var labelToDelete: ArchiveLabelName?
    @State private var changingLabel = false
    @State private var labelProblem: String?

    @State private var read = ReadState()
    @State private var generation = 0
    @State private var preparingExport = false
    @State private var saver = DocumentSaver()
    @State private var sharing: ArchiveShareTarget?
    @State private var showingIntake = false
    @State private var editingSection = false
    @State private var sectionToRename: DocumentArchive.Section?
    @State private var sectionTitle = ""
    @State private var sectionToDelete: DocumentArchive.Section?
    @State private var savingSection = false
    @State private var sectionProblem: String?

    /// Asked again once the listing was read anew: a text that changed may have the words no more.
    private struct FindRequest: Equatable {
        let term: String
        let turn: Int
    }
    @State private var turn = 0
    /// How often the listing was read. The open page reads itself again with it: its links and comments change, or it is
    /// deleted elsewhere, without the listing showing more than that, or anything.
    @State private var pass = 0

    private var term: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var passages: [String: [ArchiveFind.Passage]] {
        guard archive?.canLabel == true, found?.term == term else { return [:] }
        return Dictionary(found?.result.results.map { ($0.id, $0.passages) } ?? [], uniquingKeysWith: { first, _ in first })
    }

    init(client: APIClient, layout: ArchiveLayout = .sheet, initialDocumentID: String? = nil,
         file: ArchiveFilePage? = nil, open: @escaping (SidebarPin) -> Void) {
        self.client = client
        self.file = file
        self.layout = layout
        self.open = open
        _path = State(initialValue: initialDocumentID.map { [ArchiveRoute.document($0)] } ?? [])
    }

    var body: some View {
        content
        // Kept behind another tab, it waits; shown again, it asks at once. What an instance adds meanwhile appears.
        .task(id: pageChrome == .hidden) {
            guard pageChrome != .hidden else { return }
            while !Task.isCancelled {
                await refresh()
                if layout == .sheet { break }
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
        .task(id: preparingExport) {
            if preparingExport { await prepareExport() }
        }
        .documentExport(saver)
        .sheet(item: $sharing) { target in
            ArchiveSharingSheet(client: client, target: target, changed: refresh)
        }
        .sheet(isPresented: $showingIntake) {
            ArchiveIntakeSheet(client: client, changed: refresh)
        }
        .alert(sectionToRename == nil ? Text("New Section", tableName: "DocumentArchive")
                                      : Text("Rename Section", tableName: "DocumentArchive"),
               isPresented: $editingSection) {
            TextField(text: $sectionTitle) { Text("Section Name", tableName: "DocumentArchive") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
            Button {
                let id = sectionToRename?.id
                let title = sectionTitle
                changeSection { _ = try await client.saveArchiveSection(id: id, title: title) }
            } label: { Text("Save", tableName: "DocumentArchive") }
            .disabled(sectionTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .confirmationDialog(Text("Delete Section?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { sectionToDelete != nil }, set: { if !$0 { sectionToDelete = nil } }),
                            titleVisibility: .visible, presenting: sectionToDelete) { section in
            Button(role: .destructive) {
                changeSection { _ = try await client.deleteArchiveSection(section.id) }
            } label: { Text("Delete Section", tableName: "DocumentArchive") }
        } message: { section in
            Text("Empty “\(section.title)” before deleting it, including documents in the trash.", tableName: "DocumentArchive")
        }
        .alert(Text("Couldn’t change the section", tableName: "DocumentArchive"),
               isPresented: Binding(get: { sectionProblem != nil }, set: { if !$0 { sectionProblem = nil } })) {
            Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
        } message: {
            Text(sectionProblem ?? "")
        }
    }

    @ViewBuilder
    private var content: some View {
        switch layout {
        case .sheet:
            NavigationStack(path: $path) {
                listColumn
                    .navigationTitle(Text("Document Archive", tableName: "DocumentArchive"))
                    .uxSearchable(text: $query, prompt: searchPrompt)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                        #if os(macOS)
                        // A sheet on the Mac shows one primary action only, of a group too: the two are one item.
                        ToolbarItem(placement: .primaryAction) { HStack { actions }.fixedSize() }
                        #else
                        ToolbarItemGroup(placement: .primaryAction) { actions }
                        #endif
                    }
                    .archiveDestinations(client: client, open: open, changed: refresh,
                                         closeArchive: { dismiss() }, canShare: archive.map { $0.canShare == true })
            }
            .sheetFrame(minWidth: 620, minHeight: 640)
            .staysThroughQuit()
        case .pane:
            let title = String(localized: "Archive", table: "DocumentArchive")
            #if os(macOS)
            pane
                .navigationTitle(windowTitle ?? title)
                .pageActions(title: title) { actions }
            #else
            pane
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItemGroup(placement: .primaryAction) { actions } }
            #endif
        case .stack:
            listColumn
                .modifier(ArchivePushes { route in
                    ArchivePushedPage(page: ArchivePage(route: route, client: client, open: open, changed: refresh,
                                                        canShare: archive.map { $0.canShare == true }, file: file))
                })
                .navigationTitle(Text("Archive", tableName: "DocumentArchive"))
                .uxSearchable(text: $query, prompt: searchPrompt)
                #if os(iOS)
                .navigationBarTitleDisplayMode(.inline)
                #endif
                .toolbar { ToolbarItemGroup(placement: .primaryAction) { actions } }
        }
    }

    private var searchPrompt: Text {
        archive?.canLabel == true ? Text("Search title, path or text", tableName: "DocumentArchive")
                                  : Text("Search title or path", tableName: "DocumentArchive")
    }

    private var listColumn: some View {
        VStack(spacing: 0) {
            LoadWarnings(read.failure, retry: refresh)
                .padding(.horizontal, Design.Space.gutter)
            if let archive {
                archiveList(archive)
                    .safeAreaInset(edge: .bottom, spacing: 0) {
                        VStack(spacing: 0) {
                            if preparingExport {
                                DocumentStatus(text: String(localized: "Preparing the archive…", table: "DocumentArchive"),
                                               color: Color.textSecondary)
                            }
                            backupFooter(archive.backup)
                        }
                    }
            } else if read.isPending(hasRows: false) {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
        .uxScreen("archive")
        .background(Color.canvas)
        .task(id: FindRequest(term: archive?.canLabel == true ? term : "", turn: turn)) {
            await find(archive?.canLabel == true ? term : "")
        }
        .refreshable { await refresh() }
    }

    /// The list beside the document chosen in it. Only the layout changes with the width, so that the list's place and
    /// the document's are kept when the window is made narrower.
    private var pane: some View {
        let showList = !narrow || path.isEmpty
        let showPage = !narrow || !path.isEmpty
        let columns = narrow ? AnyLayout(ZStackLayout()) : AnyLayout(HStackLayout(spacing: 0))
        return columns {
            VStack(spacing: 0) {
                TextField(text: $query, prompt: searchPrompt) { searchPrompt }
                    .textFieldStyle(.roundedBorder)
                    .padding(Design.Space.s8)
                listColumn
            }
            .frame(minWidth: narrow ? 0 : 340, maxWidth: narrow ? .infinity : 340)
            .opacity(showList ? 1 : 0)
            .allowsHitTesting(showList)
            .accessibilityHidden(!showList)
            Divider()
                .frame(width: narrow ? 0 : nil, height: narrow ? 0 : nil)
                .opacity(narrow ? 0 : 1)
            page
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .opacity(showPage ? 1 : 0)
                .allowsHitTesting(showPage)
                .accessibilityHidden(!showPage)
        }
        .frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        .onGeometryChange(for: Bool.self) { $0.size.width < 700 } action: { narrow = $0 }
    }

    @ViewBuilder
    private var page: some View {
        if let route = path.last {
            ArchivePage(route: route, client: client, open: open, changed: refresh,
                        canShare: archive.map { $0.canShare == true },
                        pass: pass)
                .id(ArchiveStep(depth: path.count, route: route))
                .environment(\.archivePages, ArchivePages(
                    follow: { path.append($0) }, bar: true,
                    back: path.count > 1 || narrow ? { _ = path.popLast() } : nil,
                    leave: { path.removeAll { $0 == route } }))
        } else {
            ContentUnavailableView {
                Label { Text("No Document Selected", tableName: "DocumentArchive") } icon: { Image(systemName: "archivebox") }
            } description: {
                Text("Choose a document from the list.", tableName: "DocumentArchive")
            }
        }
    }

    private struct ArchiveStep: Hashable {
        let depth: Int
        let route: ArchiveRoute
    }

    /// The document on screen, as the pane's list shows it. Choosing another starts anew from it.
    private var chosen: Binding<String?> {
        Binding(get: {
            for case .document(let id) in path.reversed() { return id }
            return nil
        }, set: { id in
            if let id { path = [.document(id)] }
        })
    }

    @ViewBuilder
    private func documentList(@ViewBuilder _ rows: () -> some View) -> some View {
        if layout == .pane {
            List(selection: chosen, content: rows)
                .listStyle(.sidebar)
                .scrollContentBackground(.hidden)
                #if os(macOS)
                .background(QuietListSelection())
                #endif
        } else {
            List(content: rows)
        }
    }

    private func archiveList(_ archive: DocumentArchive) -> some View {
        let filters = archive.canLabel ? self.filters : ArchiveFilters()
        let hits = passages
        let matching = archive.documents.filter { doc in
            filters.includes(doc) && (doc.matchesArchiveQuery(term) || (doc.trashed == nil && hits[doc.id] != nil))
        }
        let byTime = archive.canLabel && timeline
        let groups = archive.grouped(matching)
        let months = byTime ? DocumentArchive.timeline(matching) : []
        let emptySections = archive.canShare == true && term.isEmpty && filters == ArchiveFilters()
            ? archive.sections.filter { section in !groups.sections.contains { $0.id == section.id } }
            : []
        let empty = byTime ? months.isEmpty : groups.sections.isEmpty && groups.trash.isEmpty && emptySections.isEmpty
        return VStack(spacing: 0) {
            if archive.canLabel {
                HStack {
                    filterMenu(archive)
                    Spacer()
                    Picker(selection: $timeline) {
                        Text("By section", tableName: "DocumentArchive").tag(false)
                        Text("Timeline", tableName: "DocumentArchive").tag(true)
                    } label: { Text("Archive layout", tableName: "DocumentArchive") }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .fixedSize()
                }
                .padding(.horizontal, Design.Space.gutter)
                .padding(.vertical, Design.Space.s8)
                if !term.isEmpty, failedFind == term {
                    Text("Couldn’t search document text.", tableName: "DocumentArchive")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                }
            }
            documentList {
                if byTime {
                    ForEach(months) { group in
                        Section {
                            rows(group.documents, hits: hits, showsLabels: true)
                        } header: {
                            Text(group.month.start, format: monthFormat(yearOnly: group.month.yearOnly))
                        }
                    }
                } else {
                    ForEach(groups.sections) { group in
                        Section {
                            rows(group.documents, hits: hits, showsLabels: archive.canLabel)
                        } header: {
                            if archive.canShare == true, let section = archive.sections.first(where: { $0.id == group.id }) {
                                sectionHeader(section)
                            } else {
                                Text(group.title)
                            }
                        }
                    }
                    ForEach(emptySections) { section in
                        Section {
                            Text("No documents in this section.", tableName: "DocumentArchive")
                                .foregroundStyle(Color.textSecondary)
                        } header: {
                            sectionHeader(section)
                        }
                    }
                    if !groups.trash.isEmpty {
                        Section {
                            rows(groups.trash, hits: [:], showsLabels: archive.canLabel)
                        } header: { Text("Trash", tableName: "DocumentArchive") }
                    }
                }
                if empty {
                    if archive.documents.isEmpty {
                        Text("No documents in the archive yet.", tableName: "DocumentArchive")
                    } else {
                        Text("No matching documents.", tableName: "DocumentArchive")
                    }
                }
            }
        }
        .alert(Text("Filter by Period", tableName: "DocumentArchive"), isPresented: $editingPeriod) {
            TextField(text: $periodName) { Text("YYYY, YYYY-MM or YYYY-MM-DD", tableName: "DocumentArchive") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
            Button {
                self.filters.period = enteredPeriod
            } label: { Text("Apply", tableName: "DocumentArchive") }
            .disabled(enteredPeriod == nil)
        } message: {
            Text("Enter a year, month or day.", tableName: "DocumentArchive")
        }
        .alert(Text("Rename Label", tableName: "DocumentArchive"), isPresented: $renamingLabel) {
            TextField(text: $labelName) { Text("Label Name", tableName: "DocumentArchive") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
            Button {
                if let label = labelToRename { changeLabel(label, to: labelName.trimmingCharacters(in: .whitespacesAndNewlines)) }
            } label: { Text("Save", tableName: "DocumentArchive") }
            .disabled(labelName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .confirmationDialog(Text("Delete Label?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { labelToDelete != nil }, set: { if !$0 { labelToDelete = nil } }),
                            titleVisibility: .visible, presenting: labelToDelete) { label in
            Button(role: .destructive) { changeLabel(label, to: nil) } label: { Text("Delete Label", tableName: "DocumentArchive") }
        } message: { label in
            Text("“\(label.name)” will be removed from all documents. The documents will not be deleted.", tableName: "DocumentArchive")
        }
        .alert(Text("Couldn’t change the label", tableName: "DocumentArchive"),
               isPresented: Binding(get: { labelProblem != nil }, set: { if !$0 { labelProblem = nil } })) {
            Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
        } message: { Text(labelProblem ?? "") }
    }

    private var enteredPeriod: ArchivePeriod? { ArchivePeriod(periodName.trimmingCharacters(in: .whitespacesAndNewlines)) }

    private func monthFormat(yearOnly: Bool) -> Date.FormatStyle {
        let format = Date.FormatStyle(timeZone: TimeZone(secondsFromGMT: 0)!).year()
        return yearOnly ? format : format.month(.wide)
    }

    private func filterMenu(_ archive: DocumentArchive) -> some View {
        let active = [filters.collection, filters.tag, filters.person, filters.period?.name].compactMap { $0 }
        return Menu {
            labelFilter(.collection, selection: $filters.collection, archive: archive)
            labelFilter(.tag, selection: $filters.tag, archive: archive)
            labelFilter(.person, selection: $filters.person, archive: archive)
            Menu {
                Button {
                    periodName = filters.period?.name ?? ""
                    editingPeriod = true
                } label: {
                    Text("Choose Period…", tableName: "DocumentArchive")
                }
                if filters.period != nil {
                    Button { filters.period = nil } label: { Text("Any Period", tableName: "DocumentArchive") }
                }
            } label: {
                if let period = filters.period {
                    Text("Period: \(period.name)", tableName: "DocumentArchive")
                } else {
                    Text("Period", tableName: "DocumentArchive")
                }
            }
            Divider()
            Button { filters = ArchiveFilters() } label: { Text("Clear Filters", tableName: "DocumentArchive") }
                .disabled(active.isEmpty)
        } label: {
            Label {
                if active.isEmpty {
                    Text("Filters", tableName: "DocumentArchive")
                } else {
                    Text(active.joined(separator: " · ")).lineLimit(1)
                }
            } icon: { Image(systemName: "line.3.horizontal.decrease") }
        }
        .accessibilityLabel(Text("Filters", tableName: "DocumentArchive"))
        .accessibilityValue(Text(active.joined(separator: " · ")))
        .disabled(changingLabel)
    }

    private func labelFilter(_ kind: ArchiveLabelKind, selection: Binding<String?>, archive: DocumentArchive) -> some View {
        let names = archiveLabelNames(kind, in: archive.documents)
        return Menu {
            Picker(selection: selection) {
                Text("Any", tableName: "DocumentArchive").tag(nil as String?)
                ForEach(names, id: \.self) { name in Text(name).tag(Optional(name)) }
            } label: { Text(archiveLabelTitle(kind)) }
            if !names.isEmpty {
                Menu {
                    ForEach(names, id: \.self) { name in
                        Menu(name) {
                            Button {
                                labelToRename = ArchiveLabelName(kind: kind, name: name)
                                labelName = name
                                renamingLabel = true
                            } label: { Text("Rename…", tableName: "DocumentArchive") }
                            Button(role: .destructive) {
                                labelToDelete = ArchiveLabelName(kind: kind, name: name)
                            } label: { Text("Delete…", tableName: "DocumentArchive") }
                        }
                    }
                } label: { Text("Manage Labels", tableName: "DocumentArchive") }
            }
        } label: {
            if let name = selection.wrappedValue {
                Text("\(archiveLabelTitle(kind)): \(name)", tableName: "DocumentArchive")
            } else {
                Text(archiveLabelTitle(kind))
            }
        }
    }

    private func changeLabel(_ label: ArchiveLabelName, to name: String?) {
        guard !changingLabel else { return }
        changingLabel = true
        Task {
            defer { changingLabel = false }
            do {
                _ = try await client.renameArchiveLabel(label, to: name)
                switch label.kind {
                case .collection where filters.collection?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.collection = name
                case .tag where filters.tag?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.tag = name
                case .person where filters.person?.caseInsensitiveCompare(label.name) == .orderedSame:
                    filters.person = name
                default: break
                }
                await refresh()
            } catch {
                labelProblem = APIError.from(error)?.message
            }
        }
    }

    private func find(_ term: String) async {
        guard !Task.isCancelled else { return }
        if found?.term != term { found = nil }
        failedFind = nil
        guard !term.isEmpty else { return }
        do {
            try await Task.sleep(for: .milliseconds(300))
            let result = try await client.findArchive(term)
            guard !Task.isCancelled else { return }
            found = (term, result)
        } catch {
            if !Task.isCancelled { (found, failedFind) = (nil, term) }
        }
    }

    @ViewBuilder
    private var actions: some View {
        Button { preparingExport = true } label: {
            Label {
                Text("Export Archive…", tableName: "DocumentArchive")
            } icon: {
                Image(systemName: "square.and.arrow.up")
            }
        }
        .disabled(preparingExport || saver.file != nil || archive?.documents.isEmpty != false)
        Button { Task { await refresh() } } label: {
            Label { Text("Refresh", tableName: "DocumentArchive") } icon: { Image(systemName: "arrow.clockwise") }
        }
        if archive?.canShare == true || archive?.canLeaveOut == true {
            Menu {
                if archive?.canLeaveOut == true {
                    Button { showingIntake = true } label: {
                        Text("What Enters the Archive", tableName: "DocumentArchive")
                    }
                }
                if archive?.canShare == true {
                    Button { sharing = .whole } label: {
                        Text("Who can see the whole archive", tableName: "DocumentArchive")
                    }
                    Button { editSection(nil) } label: { Text("New Section…", tableName: "DocumentArchive") }
                }
            } label: {
                Label { Text("Archive actions", tableName: "DocumentArchive") } icon: { Image(systemName: "ellipsis.circle") }
            }
            .accessibilityLabel(Text("Archive actions", tableName: "DocumentArchive"))
            .disabled(savingSection)
        }
    }

    private func sectionHeader(_ section: DocumentArchive.Section) -> some View {
        HStack {
            Text(section.title)
            Spacer()
            Button { sharing = .section(section) } label: {
                Text("Who can see it", tableName: "DocumentArchive")
            }
            .buttonStyle(.borderless)
            Menu {
                Button { editSection(section) } label: { Text("Rename Section…", tableName: "DocumentArchive") }
                Button(role: .destructive) { sectionToDelete = section } label: {
                    Text("Delete Section…", tableName: "DocumentArchive")
                }
            } label: {
                Label { Text("Section actions", tableName: "DocumentArchive") } icon: { Image(systemName: "ellipsis.circle") }
                    .labelStyle(.iconOnly)
            }
            .menuIndicator(.hidden)
            .menuStyle(.button)
            .buttonStyle(.borderless)
            .fixedSize()
            .accessibilityLabel(Text("Actions for \(section.title)", tableName: "DocumentArchive"))
        }
        .disabled(savingSection)
    }

    private func editSection(_ section: DocumentArchive.Section?) {
        sectionToRename = section
        sectionTitle = section?.title ?? ""
        editingSection = true
    }

    private func changeSection(_ change: @escaping @MainActor () async throws -> Void) {
        guard !savingSection else { return }
        savingSection = true
        Task {
            defer { savingSection = false }
            do {
                try await change()
                await refresh()
            } catch {
                sectionProblem = APIError.from(error)?.message
            }
        }
    }

    private func prepareExport() async {
        defer { preparingExport = false }
        let url = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString).zip")
        defer { try? FileManager.default.removeItem(at: url) }
        do {
            try await client.downloadArchive(to: url)
            // Mapped, not read: the archive can be large. The mapping outlives the file's name, so the file goes now,
            // and nothing that closes while the system saves can take it away.
            let data = try Data(contentsOf: url, options: .mappedIfSafe)
            try Task.checkCancellation()
            saver.save(data, name: String(localized: "SHAFT archive", table: "DocumentArchive") + ".zip")
        } catch {
            guard !Task.isCancelled, let failure = APIError.from(error) else { return }
            saver.problem = failure.status == 404
                ? String(localized: "Update SHAFT on the server to export the archive.", table: "DocumentArchive")
                : failure.message
        }
    }

    private func rows(_ documents: [ArchivedDocument], hits: [String: [ArchiveFind.Passage]], showsLabels: Bool) -> some View {
        ForEach(documents) { doc in
            documentRow(doc.id) {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(doc.title).font(.headline).foregroundStyle(Color.textPrimary)
                    Text(verbatim: "\(doc.instance) · \(doc.path)")
                    if showsLabels {
                        let names = doc.labels.filter { $0.knownKind != nil }.map(\.name)
                        if !names.isEmpty { Text(names.joined(separator: " · ")).lineLimit(1) }
                        if let passages = hits[doc.id] {
                            ForEach(passages.indices, id: \.self) { index in
                                let passage = passages[index]
                                Text(archivePassage(passage))
                                    .font(.footnote)
                            }
                        }
                    }
                    Text(doc.at, format: .dateTime.day().month().year().hour().minute())
                    if doc.versions == 1 {
                        Text("1 version", tableName: "DocumentArchive")
                    } else {
                        Text("\(doc.versions) versions", tableName: "DocumentArchive")
                    }
                    if doc.openComments == 1 {
                        Text("1 open comment", tableName: "DocumentArchive")
                    } else if doc.openComments > 1 {
                        Text("\(doc.openComments) open comments", tableName: "DocumentArchive")
                    }
                    if !doc.waiting.isEmpty {
                        Label {
                            Text("Waiting Texts", tableName: "DocumentArchive")
                        } icon: {
                            Image(systemName: "tray")
                        }
                        .font(.caption)
                        .accessibilityLabel(doc.waiting.count == 1
                            ? Text("1 waiting text", tableName: "DocumentArchive")
                            : Text("\(doc.waiting.count) waiting texts", tableName: "DocumentArchive"))
                    }
                    archiveFileStatus(doc.file)
                    if let problem = doc.problem {
                        Text(problem).foregroundStyle(Color.warning)
                    }
                }
                .font(.subheadline)
                .foregroundStyle(Color.textSecondary)
                .accessibilityElement(children: .combine)
            }
        }
    }

    @ViewBuilder
    private func documentRow(_ id: String, @ViewBuilder _ label: @escaping () -> some View) -> some View {
        if layout == .pane {
            label()
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, Design.Space.s4)
                .tag(id)
                .listRowBackground(RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
                    .fill(chosen.wrappedValue == id ? Color.rowSelected : Color.clear)
                    .padding(.horizontal, Design.Space.s8))
        } else {
            ArchivePageLink(route: .document(id), title: label)
        }
    }

    private func backupFooter(_ backup: DocumentArchive.Backup) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if let date = backup.at {
                Text("Last good backup: \(date.formatted(date: .abbreviated, time: .shortened))", tableName: "DocumentArchive")
            } else {
                Text("No successful backup yet.", tableName: "DocumentArchive")
            }
            Text("Archive size: \(Int64(backup.bytes).formatted(.byteCount(style: .file)))", tableName: "DocumentArchive")
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.gutter)
        .background(Color.canvas)
    }

    private func refresh() async {
        generation += 1
        let request = generation
        do {
            let result = try await client.archive()
            guard request == generation, !Task.isCancelled else { return }
            if archive != result || failedFind != nil {
                archive = result
                turn += 1
            }
            pass += 1
            read.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            read.fail(error)
        }
    }
}

struct ArchivedDocumentView: View {
    let id: String
    let client: APIClient
    let open: (SidebarPin) -> Void
    let changed: @MainActor () async -> Void
    var closeArchive: (() -> Void)? = nil
    var canShare: Bool? = nil
    /// How often the list beside it was read: each time, the page reads itself again.
    var pass = 0

    @Environment(\.dismiss) private var dismiss
    @Environment(\.archivePages) private var archivePages
    @State private var detail: ArchivedDocumentDetail?
    @State private var pages: [String] = []
    @State private var read = ReadState()
    @State private var history = false
    @State private var editingLabels = false
    @State private var linking: ArchiveLinkRequest?
    @State private var moving = false
    @State private var standaloneCanShare = false
    @State private var confirmingDelete = false
    @State private var leadSHA: String?
    @State private var confirmingRelease = false
    @State private var waiting: ArchivedWaitingText?
    @State private var opening = false
    @State private var writing = false
    @State private var writeProblem: String?
    @State private var resultMessage: String?
    @State private var generation = 0
    @State private var reading = 0

    var body: some View {
        VStack(spacing: 0) {
            LoadWarnings(read.failure) { await load() }
                .padding(.horizontal, Design.Space.gutter)
            if let writeProblem {
                Text(writeProblem)
                    .foregroundStyle(Color.warning)
                    .padding(Design.Space.gutter)
            }
            if let detail {
                document(detail)
            } else if read.isPending(hasRows: false) {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Color.canvas)
        .modifier(ArchivePageTitle(title: detail?.document.title
                                   ?? String(localized: "Archived Document", table: "DocumentArchive")) {
            if let detail { actions(detail).disabled(writing) }
        })
        .toolbar {
            if let closeArchive {
                ToolbarItem(placement: .confirmationAction) { Button("Done", action: closeArchive).disabled(writing) }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        // While it is being opened, that request reads it anyway, and must be the last one to do its work.
        // One slower than the time between two is left to end: begun again each time, it never would.
        .onChange(of: pass) { if !writing, !opening, reading == 0 { Task { await load() } } }
        .task(id: opening) {
            guard opening else { return }
            defer { opening = false }
            await load(openLive: true)
        }
        .task {
            if canShare == nil {
                standaloneCanShare = (try? await client.archive())?.canShare == true
            }
        }
        .sheet(isPresented: $moving) {
            if let doc = detail?.document {
                ArchiveMoveSheet(client: client, document: doc) {
                    await load()
                    await changed()
                }
            }
        }
        .sheet(isPresented: $history) { DocumentHistory(archiveID: id, client: client) }
        .sheet(isPresented: $editingLabels) {
            if let doc = detail?.document {
                ArchiveLabelsSheet(client: client, document: doc) { labels in
                    generation += 1
                    detail?.document.labels = labels
                    await changed()
                }
            }
        }
        .sheet(item: $linking) { request in
            ArchiveLinkPicker(client: client, source: id, request: request, changed: {
                await load()
            }, stale: {
                writeProblem = String(localized: "The document changed in the meantime. Look at it again.", table: "DocumentArchive")
                await load()
            })
        }
        .sheet(item: $waiting) { selected in
            ArchiveWaitingPreview(
                id: id, waiting: selected.id, writerCanRead: selected.byCanRead, client: client, writing: $writing, writeProblem: $writeProblem,
                accept: { sha, reload in change(.accept(waiting: selected.id), sha: sha, reload: reload) },
                discard: { change(.discard(waiting: selected.id)) }
            )
        }
        .confirmationDialog(Text("Delete for Good?", tableName: "DocumentArchive"),
                            isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button(role: .destructive) { change(.delete) } label: {
                Text("Delete for Good", tableName: "DocumentArchive")
            }
        } message: {
            Text("Every version will be deleted. Backups made before keep it until they expire, normally within four weeks.", tableName: "DocumentArchive")
        }
        .confirmationDialog(Text("Make This Version Count?", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { leadSHA != nil }, set: { if !$0 { leadSHA = nil } }),
                            titleVisibility: .visible, presenting: leadSHA) { sha in
            Button { change(.lead, sha: sha) } label: { Text("Make This Version Count", tableName: "DocumentArchive") }
        } message: { _ in
            Text("The instance will work on a copy. Its changes become versions when it finishes. Where you both changed the same words, yours stay.", tableName: "DocumentArchive")
        }
        .confirmationDialog(Text("Follow the Instance's File Again?", tableName: "DocumentArchive"),
                            isPresented: $confirmingRelease, titleVisibility: .visible) {
            Button { change(.release) } label: { Text("Follow the Instance's File Again", tableName: "DocumentArchive") }
        } message: {
            Text("The instance’s file gets the current version. The archive will follow that file again.", tableName: "DocumentArchive")
        }
        .safeAreaBar(edge: .bottom) {
            if let resultMessage { DocumentStatus(text: resultMessage, color: Color.textSecondary) }
        }
        .task(id: resultMessage) {
            guard resultMessage != nil else { return }
            try? await Task.sleep(for: .seconds(6))
            if !Task.isCancelled { resultMessage = nil }
        }
        .interactiveDismissDisabled(writing)
    }

    private func document(_ detail: ArchivedDocumentDetail) -> some View {
        let doc = detail.document
        return ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s16) {
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    Text(verbatim: "\(doc.instance) · \(doc.path)").foregroundStyle(Color.textSecondary)
                    archiveFileStatus(doc.file)
                    if doc.trashed != nil { Text("In the Trash", tableName: "DocumentArchive") }
                    if doc.leads {
                        Text("This version counts. The instance works on a copy.", tableName: "DocumentArchive")
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                    }
                    if let problem = doc.problem { Text(problem).foregroundStyle(Color.warning) }
                    if let moved = doc.movedTo {
                        VStack(alignment: .leading, spacing: Design.Space.s8) {
                            Text("Possible new location: \(moved)", tableName: "DocumentArchive")
                            Button { change(.moved(path: moved)) } label: {
                                Text("It Was Moved", tableName: "DocumentArchive")
                            }
                            .buttonStyle(.bordered)
                            .disabled(writing)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Design.Space.s12)
                        .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
                    }
                    if doc.file == "there" {
                        Button { opening = true } label: {
                            Text("Open Document", tableName: "DocumentArchive")
                        }
                        .buttonStyle(.bordered)
                        .disabled(writing || opening)
                    }
                }
                if detail.canLabel {
                    Divider()
                    ArchiveLabelsBlock(labels: doc.labels) { editingLabels = true }
                        .disabled(writing)
                    ArchiveLinksBlock(links: detail.links, remove: removeLink)
                        .disabled(writing)
                }
                if detail.canLead && !doc.waiting.isEmpty {
                    Divider()
                    waitingTexts(doc.waiting)
                }
                Divider()
                archiveText(detail)
                    .environment(\.openURL, ChatLink.action(instance: nil, open: nil))
                if !detail.threads.isEmpty {
                    Divider()
                    Text("Comments", tableName: "DocumentArchive").font(.headline)
                    ForEach(detail.threads) { thread in
                        CommentThreadView(thread: thread, docs: nil, reply: {}, edit: { _ in })
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .readingColumn()
            .padding(.vertical, Design.Space.s12)
        }
        .readingTextSize()
    }

    @ViewBuilder
    private func archiveText(_ detail: ArchivedDocumentDetail) -> some View {
        if detail.canLabel {
            ArchiveSelectionPage(text: detail.text, sha: detail.document.sha, pages: pages) { anchor, sha in
                guard !writing else { return }
                writeProblem = nil
                linking = .citation(anchor: anchor, sha: sha)
            }
        } else {
            DocumentVersionView(pages: pages, marked: false).textSelection(.enabled)
        }
    }

    private func removeLink(_ link: String) {
        guard !writing else { return }
        writing = true
        writeProblem = nil
        Task {
            defer { writing = false }
            do {
                _ = try await client.removeArchiveLink(link)
                await load()
            } catch {
                writeProblem = APIError.from(error)?.message
            }
        }
    }

    private func waitingTexts(_ texts: [ArchivedWaitingText]) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Waiting Texts", tableName: "DocumentArchive").font(.headline)
            Text("Backups and the downloaded archive leave out waiting texts.", tableName: "DocumentArchive")
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
            ForEach(texts) { text in
                Button {
                    writeProblem = nil
                    waiting = text
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(text.at, format: .dateTime.day().month().year().hour().minute())
                            WaitingTextWriter(by: text.by, canRead: text.byCanRead)
                            Text(waitingReason(text.reason, fallback: text.why)).foregroundStyle(Color.textSecondary)
                        }
                        Spacer()
                        Image(systemName: "chevron.forward").accessibilityHidden(true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(Design.Space.s12)
                    .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(writing)
                .accessibilityElement(children: .combine)
            }
        }
    }

    private func actions(_ detail: ArchivedDocumentDetail) -> some View {
        let doc = detail.document
        return Menu {
            Button { history = true } label: {
                Label { Text("Versions", tableName: "DocumentArchive") } icon: { Image(systemName: "clock.arrow.circlepath") }
            }
            Button { Task { await load() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
            Divider()
            if canShare ?? standaloneCanShare {
                Button { moving = true } label: { Text("Move to Section…", tableName: "DocumentArchive") }
            }
            if detail.canLabel {
                Button {
                    writeProblem = nil
                    linking = .document
                } label: { Text("Link to Document…", tableName: "DocumentArchive") }
            }
            if doc.trashed == nil {
                if detail.canLead && doc.file != "deleted" {
                    if doc.leads {
                        Button { confirmingRelease = true } label: {
                            Text("Follow the Instance's File Again", tableName: "DocumentArchive")
                        }
                    } else {
                        Button { leadSHA = doc.sha } label: {
                            Text("Make This Version Count", tableName: "DocumentArchive")
                        }
                    }
                }
                Button(role: .destructive) { change(.trash) } label: {
                    Text("Move to Trash", tableName: "DocumentArchive")
                }
            } else {
                Button { change(.untrash) } label: { Text("Take Out of Trash", tableName: "DocumentArchive") }
                Button(role: .destructive) { confirmingDelete = true } label: {
                    Text("Delete for Good…", tableName: "DocumentArchive")
                }
            }
        } label: {
            Label { Text("Archive actions", tableName: "DocumentArchive") } icon: { Image(systemName: "ellipsis.circle") }
        }
    }

    private func load(openLive: Bool = false) async {
        generation += 1
        reading += 1
        defer { reading -= 1 }
        let request = generation
        do {
            let result = try await client.archiveDoc(id)
            let source = result.text
            let rendered = await Task.detached(priority: .userInitiated) {
                DocumentVersionText.cleanPages(source)
            }.value
            guard request == generation, !Task.isCancelled else { return }
            if pages != rendered { pages = rendered }
            if detail != result { detail = result }
            read.succeed()
            let doc = result.document
            if openLive, !writing, doc.file == "there" {
                open(SidebarPin(instance: doc.instance, document: doc.path))
            }
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            if APIError.from(error)?.status == 404 { detail = nil }
            read.fail(error)
        }
    }

    private func change(_ action: ArchiveChange, sha: String? = nil, reload: (@MainActor () async -> Void)? = nil) {
        guard !writing else { return }
        writing = true
        writeProblem = nil
        resultMessage = nil
        Task {
            defer { writing = false }
            do {
                _ = try await client.changeArchiveDoc(id, action: action, sha: sha)
                waiting = nil
                generation += 1
                if action == .delete {
                    await changed()
                    if let leave = archivePages?.leave { leave() } else { dismiss() }
                } else {
                    detail = nil
                    read.reset()
                    await load()
                    await changed()
                    resultMessage = archiveChangeMessage(action)
                }
            } catch APIError.server(409, let refusal) where refusal.code == "changed" {
                writeProblem = String(localized: "The document changed in the meantime. Look at it again.", table: "DocumentArchive")
                if let reload {
                    await reload()
                    await load()
                } else {
                    detail = nil
                    read.reset()
                    await load()
                }
            } catch {
                let problem = APIError.from(error)
                writeProblem = problem?.message
                if problem?.status == 404, waiting != nil {     // a newer text took its place, or it was answered elsewhere
                    waiting = nil
                    generation += 1
                    detail = nil
                    read.reset()
                    await load()
                }
            }
        }
    }
}

private struct WaitingTextWriter: View {
    let by: String?
    let canRead: Bool

    var body: some View {
        if let by, !by.isEmpty {
            Text("Written by \(by)", tableName: "DocumentArchive")
            if !canRead {
                Text("\(by) can no longer see this document.", tableName: "DocumentArchive")
                    .foregroundStyle(Color.textSecondary)
            }
        }
    }
}

private struct ArchiveWaitingPreview: View {
    let id: String
    let waiting: String
    let writerCanRead: Bool
    let client: APIClient
    @Binding var writing: Bool
    @Binding var writeProblem: String?
    let accept: (String, @escaping @MainActor () async -> Void) -> Void
    let discard: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var comparison: (detail: ArchivedWaitingTextDetail, diff: String)?
    @State private var read = ReadState()
    @State private var confirmingAccept = false
    @State private var confirmingDiscard = false

    var body: some View {
        NavigationStack {
            VStack(spacing: Design.Space.s8) {
                LoadWarnings(read.failure) { await load() }
                if let comparison {
                    WaitingTextWriter(by: comparison.detail.by, canRead: writerCanRead)
                    Text(waitingReason(comparison.detail.reason, fallback: comparison.detail.why))
                        .foregroundStyle(Color.textSecondary)
                        .padding(.horizontal, Design.Space.gutter)
                    if comparison.detail.cut {
                        Text("Only the beginning of the waiting text is shown.", tableName: "DocumentArchive")
                            .foregroundStyle(Color.textSecondary)
                            .padding(.horizontal, Design.Space.gutter)
                    }
                    if !comparison.detail.canAccept {
                        Text("You can only read or discard this text.", tableName: "DocumentArchive")
                            .foregroundStyle(Color.textSecondary)
                            .padding(.horizontal, Design.Space.gutter)
                    }
                    ScrollView {
                        VStack(alignment: .leading, spacing: Design.Space.s8) {
                            if comparison.diff.isEmpty {
                                Text("No line differences.", tableName: "DocumentArchive")
                                    .foregroundStyle(Color.textSecondary)
                                Text(verbatim: comparison.detail.now).textSelection(.enabled)
                            } else {
                                DocumentDiff(text: comparison.diff)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .readingColumn()
                        .padding(.vertical, Design.Space.s12)
                    }
                    .readingTextSize()
                    HStack {
                        if comparison.detail.canAccept {
                            Button { confirmingAccept = true } label: {
                                Text("Take This Text", tableName: "DocumentArchive")
                            }
                            .confirmationDialog(Text("Take This Text?", tableName: "DocumentArchive"),
                                                isPresented: $confirmingAccept, titleVisibility: .visible, presenting: comparison.detail.sha) { sha in
                                Button { accept(sha, load) } label: { Text("Take This Text", tableName: "DocumentArchive") }
                            } message: { _ in
                                Text("The document will become as the comparison shows.", tableName: "DocumentArchive")
                            }
                        }
                        Button(role: .destructive) { confirmingDiscard = true } label: {
                            Text("Discard", tableName: "DocumentArchive")
                        }
                        .confirmationDialog(Text("Discard This Text?", tableName: "DocumentArchive"),
                                            isPresented: $confirmingDiscard, titleVisibility: .visible) {
                            Button(role: .destructive, action: discard) {
                                Text("Discard", tableName: "DocumentArchive")
                            }
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(writing)
                } else if read.isPending(hasRows: false) {
                    ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    Spacer()
                }
                if let writeProblem {
                    Text(writeProblem).foregroundStyle(Color.warning).padding(.horizontal, Design.Space.gutter)
                }
            }
            .padding(.vertical, Design.Space.s8)
            .background(Color.canvas)
            .navigationTitle(Text("Waiting Text", tableName: "DocumentArchive"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Done", tableName: "DocumentArchive") }
                        .disabled(writing)
                }
            }
        }
        .sheetFrame(minWidth: 620, minHeight: 640)
        .interactiveDismissDisabled(writing)
        .task { await load() }
    }

    private func load() async {
        comparison = nil
        read.reset()
        do {
            let result = try await client.archiveWaiting(id, waiting: waiting)
            let diff = await Task.detached(priority: .userInitiated) {
                DocumentChanges.lineDiff(before: result.now, after: result.taken ?? result.text)
            }.value
            guard !Task.isCancelled else { return }
            comparison = (result, diff)
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
        }
    }
}

private func archiveChangeMessage(_ action: ArchiveChange) -> String? {
    switch action {
    case .lead: String(localized: "This version counts now. The instance works on a copy.", table: "DocumentArchive")
    case .release: String(localized: "The archive follows the instance’s file again.", table: "DocumentArchive")
    case .accept: String(localized: "This is now the latest version of the document. Anything it replaced is in the previous version.", table: "DocumentArchive")
    case .discard: String(localized: "Waiting text discarded.", table: "DocumentArchive")
    case .trash: String(localized: "Document moved to the trash.", table: "DocumentArchive")
    case .untrash: String(localized: "Document taken out of the trash.", table: "DocumentArchive")
    case .moved: String(localized: "The archive now follows the file at its new location.", table: "DocumentArchive")
    case .delete: nil
    }
}

private func waitingReason(_ reason: String, fallback: String) -> String {
    switch reason {
    case "conflict": String(localized: "This text and another edit made in the meantime changed the same words.", table: "DocumentArchive")
    case "long": String(localized: "This text is larger than 256 KB.", table: "DocumentArchive")
    case "before": String(localized: "The scheduled job that wrote it may have read the document as it was before.", table: "DocumentArchive")
    case "yours": String(localized: "It would remove a line you added, or bring back one you removed.", table: "DocumentArchive")
    case "costly": String(localized: "Comparing this text with the edits made in the meantime takes too long.", table: "DocumentArchive")
    case "long_together": String(localized: "Combining this text with the edits made in the meantime would exceed 256 KB.", table: "DocumentArchive")
    case "empty": String(localized: "This text is empty.", table: "DocumentArchive")
    case "not_text": String(localized: "The file does not contain valid UTF-8 text.", table: "DocumentArchive")
    case "older": String(localized: "This is an older version of the document.", table: "DocumentArchive")
    case "alone": String(localized: "The text changed while the instance was idle.", table: "DocumentArchive")
    case "stopped": String(localized: "The task writing this text stopped before it finished.", table: "DocumentArchive")
    case "late": String(localized: "This text was written just as the copy was replaced.", table: "DocumentArchive")
    case "deleted": String(localized: "You deleted the document in the meantime.", table: "DocumentArchive")
    case "restored": String(localized: "A backup was restored while this text was still waiting.", table: "DocumentArchive")
    case "unwritten": String(localized: "Restoring a backup failed to write the file. This was the last version of that file.", table: "DocumentArchive")
    case "asks": String(localized: "Another instance proposed this change.", table: "DocumentArchive")
    case "follows": String(localized: "This document follows its writer’s file. The change waits for you.", table: "DocumentArchive")
    case "first": String(localized: "A scheduled task wrote this text without the current document. What it wrote before is unknown.", table: "DocumentArchive")
    default: fallback
    }
}

@ViewBuilder
private func archiveFileStatus(_ file: String) -> some View {
    switch file {
    case "gone": Text("The file is missing.", tableName: "DocumentArchive")
    case "deleted": Text("The instance was deleted.", tableName: "DocumentArchive")
    default: EmptyView()
    }
}

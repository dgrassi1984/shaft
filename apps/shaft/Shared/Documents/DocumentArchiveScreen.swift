import SHAFTKit
import SwiftUI

enum ArchiveLayout {
    case sheet, pane, stack
}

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
    let onChange: @MainActor () async -> Void

    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.windowTitle) private var windowTitle
    @Environment(\.dismiss) private var dismiss
    @State private var path: [ArchiveRoute]
    @State private var archive: DocumentArchive?
    @State private var browser: ArchiveBrowser?
    @State private var read = ReadState()
    @State private var generation = 0
    @State private var searchFocus = 0
    @State private var turn = 0
    @State private var pass = 0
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

    private var archiveTitle: String { String(localized: "Archive", table: "DocumentArchive") }

    init(client: APIClient, layout: ArchiveLayout = .sheet, initialDocumentID: String? = nil,
         file: ArchiveFilePage? = nil, onChange: @escaping @MainActor () async -> Void = {},
         open: @escaping (SidebarPin) -> Void) {
        self.client = client
        self.file = file
        self.layout = layout
        self.open = open
        self.onChange = onChange
        _path = State(initialValue: initialDocumentID.map { [ArchiveRoute.document($0)] } ?? [])
    }

    var body: some View {
        Group {
            if layout == .sheet {
                NavigationStack { content }
                    .sheetFrame(minWidth: 620, minHeight: 640)
                    .staysThroughQuit()
            } else {
                content
            }
        }
        .task(id: pageChrome == .hidden) {
            guard pageChrome != .hidden else { return }
            while !Task.isCancelled {
                await refresh()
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
            ArchiveIntakeSheet(client: client, changed: changed)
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
        } message: { Text(sectionProblem ?? "") }
    }

    private var pages: ArchivePages {
        let back: (() -> Void)? = path.isEmpty ? nil : { pop() }
        let close: (() -> Void)? = layout == .sheet ? { dismiss() } : nil
        let before: ArchiveRoute? = path.dropLast().last { !emptied($0) }
        return ArchivePages(follow: { path.append($0) }, back: back, backTitle: before.map { title(of: $0) } ?? archiveTitle,
                            close: close, search: {
            path.removeAll()
            searchFocus += 1
        })
    }

    private var content: some View {
        ZStack {
            home
                .modifier(ArchiveVisibility(visible: path.isEmpty))
            ForEach(Array(path.enumerated()), id: \.offset) { depth, route in
                destination(route, depth: depth)
                    .id(route)
                    .modifier(ArchiveVisibility(visible: depth == path.count - 1))
            }
        }
        .background(Color.canvas)
        .uxScreen("archive")
        .environment(\.archivePages, pages)
        #if os(macOS)
        .navigationTitle(windowTitle ?? archiveTitle)
        #else
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(!path.isEmpty)
        .toolbar {
            if !path.isEmpty {
                ToolbarItem(placement: .topBarLeading) {
                    Button(action: pop) {
                        Label { Text("Back", tableName: "DocumentArchive") } icon: { Image(systemName: "chevron.backward") }
                            .labelStyle(.iconOnly)
                    }
                }
            } else if layout == .sheet {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Done", tableName: "DocumentArchive") }
                }
            }
        }
        #endif
    }

    private var home: some View {
        ArchiveHome(client: client, archive: archive, browser: browser, read: read, turn: turn, pass: pass, searchFocus: searchFocus,
                    preparingExport: preparingExport, refresh: refresh) {
            #if os(macOS)
            if layout != .sheet { homeMenu }
            #endif
        }
        #if os(macOS)
        .modifier(ArchivePageTitle(shown: layout == .sheet) { homeMenu })
        #else
        .modifier(ArchivePageTitle { homeMenu })
        #endif
    }

    @ViewBuilder
    private func destination(_ route: ArchiveRoute, depth: Int) -> some View {
        switch route {
        case .topic, .folder, .other, .all, .working:
            if let browser, let archive {
                ArchiveLists(route: route, browser: browser, archive: archive, revision: turn,
                             client: client, refresh: refresh, renameTopic: { name in
                    guard path.last == route else { return }
                    if let name {
                        path[path.count - 1] = .topic(name.folding(options: .caseInsensitive, locale: nil))
                    } else { pop() }
                })
            }
        case .trash, .sections:
            if let browser, let archive {
                archiveScroll {
                    Text(title(of: route)).archiveHeading()
                    if route == .trash {
                        if browser.trash.isEmpty {
                            Text("The trash is empty.", tableName: "DocumentArchive").foregroundStyle(Color.textSecondary)
                        }
                        ArchiveDocumentRows(documents: browser.trash)
                    } else {
                        ForEach(browser.sections) { group in
                            if archive.canShare == true, let section = browser.sectionsByID[group.id] {
                                sectionHeader(section).padding(.top, Design.Space.s12)
                            } else {
                                Text(group.title).archiveSectionHeading()
                            }
                            if group.documents.isEmpty {
                                Text("No documents in this section.", tableName: "DocumentArchive")
                                    .foregroundStyle(Color.textSecondary)
                            }
                            ArchiveDocumentRows(documents: group.documents)
                        }
                    }
                }
                .modifier(ArchivePageTitle {
                    if route == .sections && archive.canShare == true {
                        archiveMenu {
                            Button { editSection(nil) } label: { Text("New Section…", tableName: "DocumentArchive") }
                        }
                    }
                })
            }
        case .document(let id):
            ArchivedDocumentView(id: id, client: client, open: { pin in
                guard depth == path.count - 1, path.last == route else { return }
                openFile(pin)
            }, changed: changed, deleted: {
                guard path.indices.contains(depth), path[depth] == route else { return }
                path.removeSubrange(depth...)
                leaveEmptied()
            }, canSort: archive?.canSort == true, canShare: archive?.canShare == true,
               topics: browser?.topicNames ?? [], titles: browser?.titles ?? [:],
               sections: browser?.sectionsByID ?? [:], pass: pass)
        case .citation(let link):
            ArchiveCitationView(link: link, client: client, pass: pass, titles: browser?.titles ?? [:])
        case .file(let pin):
            if let file {
                file(pin, { next in
                    guard depth == path.count - 1, path.last == route else { return }
                    openFile(next)
                }, {
                    guard depth == path.count - 1, path.last == route else { return }
                    pop()
                })
            }
        }
    }

    private func title(of route: ArchiveRoute) -> String {
        switch route {
        case .topic(let key): browser?.topics.first { $0.id == .named(key) }?.name ?? key
        case .folder(let key): archiveFolderTitle(key, in: browser)
        case .other: String(localized: "Other", table: "DocumentArchive")
        case .all: String(localized: "All Documents", table: "DocumentArchive")
        case .working: String(localized: "Instances’ working notes", table: "DocumentArchive")
        case .trash: String(localized: "Trash", table: "DocumentArchive")
        case .sections: String(localized: "Sections and permissions", table: "DocumentArchive")
        case .document(let id): browser?.titles[id] ?? String(localized: "Archived Document", table: "DocumentArchive")
        case .citation: String(localized: "Citation", table: "DocumentArchive")
        case .file: String(localized: "Back", table: "DocumentArchive")
        }
    }

    /// Back, past the pages that lost their last document while another one was open above them.
    private func pop() {
        _ = path.popLast()
        leaveEmptied()
    }

    private func leaveEmptied() {
        while path.last.map(emptied) == true { path.removeLast() }
    }

    private func emptied(_ route: ArchiveRoute) -> Bool {
        switch route {
        case .topic(let key): browser?.documents(in: .named(key)).isEmpty == true
        case .folder(let key): browser?.documents(in: .folder(key)).isEmpty == true
        default: false
        }
    }

    private func openFile(_ pin: SidebarPin) {
        if file != nil { path.append(.file(pin)) } else { open(pin) }
    }

    private func changed() async {
        await refresh()
        await onChange()
    }

    private var homeMenu: some View {
        archiveMenu {
            if archive?.canLeaveOut == true {
                Button { showingIntake = true } label: { Text("What Enters the Archive", tableName: "DocumentArchive") }
            }
            if archive?.canShare == true {
                Button { sharing = .whole } label: { Text("Who can see the whole archive", tableName: "DocumentArchive") }
            }
            if archive != nil {
                Button { path.append(.sections) } label: { Text("Sections and permissions", tableName: "DocumentArchive") }
                Button { path.append(.trash) } label: { Text("Trash", tableName: "DocumentArchive") }
            }
            Button { preparingExport = true } label: { Text("Export Archive…", tableName: "DocumentArchive") }
                .disabled(preparingExport || saver.file != nil || archive?.documents.isEmpty != false)
            Button { Task { await refresh() } } label: { Text("Refresh", tableName: "DocumentArchive") }
            if let backup = archive?.backup {
                Divider()
                Button {} label: {
                    if let date = backup.at {
                        Text("Last good backup: \(date.formatted(date: .abbreviated, time: .shortened))", tableName: "DocumentArchive")
                    } else {
                        Text("No successful backup yet.", tableName: "DocumentArchive")
                    }
                }
                .disabled(true)
            }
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

    private func refresh() async {
        generation += 1
        let request = generation
        do {
            let result = try await client.archive()
            guard request == generation, !Task.isCancelled else { return }
            if archive != result {
                archive = result
                browser = ArchiveBrowser(result)
                turn += 1
            }
            // A topic without documents has no page: its last one went elsewhere, or it was renamed on another device.
            // So has a folder whose documents all have their topic by now.
            if path.last.map(emptied) == true { pop() }
            pass += 1
            read.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            read.fail(error)
        }
    }
}

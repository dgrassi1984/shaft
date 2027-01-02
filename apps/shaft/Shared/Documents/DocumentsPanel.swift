import SHAFTKit
import SwiftUI

/// The instance's documents beside the chat (an inspector on a wide screen, a sheet over the chat on a phone): the
/// list by folder, a document rendered with its comment threads, edit with a sha-checked save, delete, comments, and
/// ↩ Reply from a selection into the composer (web-and-api.md, "Documents", "Comments on a document").
struct DocumentsPanel: View {
    enum Route: Hashable {
        case folder(String)
        case doc(String)
    }

    let docs: DocumentsStore
    @Environment(ChatScreenModel.self) private var screen
    /// The sidebar's pins (Pin to Sidebar on a document), handed on to the pushed pages as the others are.
    @Environment(InstancesStore.self) private var instances
    /// The panel's own file preview: as a sheet over the chat, the chat's could not present over it.
    @State private var preview = FilePreview()
    /// Download on a row or a document's page: the bytes saved where the operator picks.
    @State private var saver = DocumentSaver()
    @State private var path: [Route] = []
    @State private var creating = false

    var body: some View {
        NavigationStack(path: $path.uxRows("documents") { $1.count > $0.count }) {
            DocsListView(folder: "", newDocument: { creating = true })
                .navigationDestination(for: Route.self) { route in
                    // Handed on explicitly: a pushed page in the iPad's inspector did not inherit them (a crash).
                    Group {
                        switch route {
                        case .folder(let folder): DocsListView(folder: folder, newDocument: { creating = true })
                        case .doc(let doc):
                            DocumentDetailView(path: doc, actions: DocumentActions(
                                archived: screen.archived,
                                openThread: Binding(get: { screen.openThread }, set: { screen.openThread = $0 }),
                                hasQuotes: { !screen.chat.draft.quotes.isEmpty },
                                reply: { text in
                                    screen.quote(text, doc: doc)
                                    if screen.documentsCover { screen.showDocuments = false }
                                },
                                openDocument: { screen.openDocument($0) }))
                            .id(doc)
                        }
                    }
                    .environment(docs)
                    .environment(screen)
                    .environment(preview)
                    .environment(saver)
                    .environment(instances)
                }
        }
        .environment(docs)
        .environment(preview)
        .environment(saver)
        .filePreview(preview)
        .documentSaver(saver)
        .onAppear {
            if screen.openDocument == nil, path.isEmpty, let doc = screen.shownDocument {
                open(doc)
            } else if screen.openDocument == nil, path.isEmpty, let folder = screen.shownFolder {
                path = Self.route(to: folder)
            } else {
                openRequested()
            }
        }
        .onChange(of: path) {
            screen.shownDocument = path.reversed().compactMap { route -> String? in
                if case .doc(let doc) = route { doc } else { nil }
            }.first
            screen.shownFolder = screen.shownDocument == nil && !currentFolder.isEmpty ? currentFolder : nil
        }
        .onChange(of: screen.openDocument) { openRequested() }
        .sheet(isPresented: $creating) {
            NewDocumentSheet(folder: currentFolder) { created in path.append(.doc(created)) }
                .environment(docs)
        }
    }

    private var currentFolder: String {
        for route in path.reversed() {
            if case .folder(let folder) = route { return folder }
        }
        return ""
    }

    private func openRequested() {
        guard let doc = screen.openDocument else { return }
        screen.openDocument = nil
        open(doc)
    }

    private func open(_ doc: String) {
        path = Self.route(to: (doc as NSString).deletingLastPathComponent) + [.doc(doc)]
    }

    /// The folders down to `folder` ("" is the root: none).
    private static func route(to folder: String) -> [Route] {
        var route: [Route] = []
        var built = ""
        for part in folder.split(separator: "/") {
            built = built.isEmpty ? String(part) : built + "/" + part
            route.append(.folder(built))
        }
        return route
    }
}

/// One folder level: its subfolders (with what they hold) first, then its documents, in the chosen order.
struct DocsListView: View {
    let folder: String
    var newDocument: () -> Void
    @Environment(DocumentsStore.self) private var docs
    @Environment(ChatScreenModel.self) private var screen
    @Environment(DocumentSaver.self) private var saver
    @Environment(InstancesStore.self) private var instances
    @Environment(\.dismiss) private var dismiss
    @AppStorage("docs.sort") private var sort = DocsTree.Sort.modified.rawValue
    @AppStorage("docs.ascending") private var ascending = false
    @AppStorage("docs.favoritesOnly") private var favoritesOnly = false
    @State private var favoriteProblem: String?
    @State private var archiveSelection: ArchiveSelection?
    @State private var archiveProblem: String?
    @State private var leavingArchive: ArchiveIntakeTarget?
    @State private var changingIntake = false
    @State private var keepingFolder: (path: String, readers: String)?
    @State private var renameTarget: PageRenameTarget?
    @State private var renameProblem: String?
    private var canRename: Bool { docs.list?.canRename == true && !screen.archived }
    #if os(macOS)
    @State private var pageWidth: CGFloat = 0
    #endif

    var body: some View {
        let order = DocsTree.Sort(rawValue: sort) ?? .modified
        let entries = docs.list?.docs ?? []
        let offersFavorites = folder.isEmpty && entries.contains(where: \.favoriteSupported)
        let showingFavorites = offersFavorites && favoritesOnly
        let level = showingFavorites ? DocsTree.favorites(entries, sort: order, ascending: ascending)
            : DocsTree.level(entries, in: folder, sort: order, ascending: ascending)
        let hasRows = !level.folders.isEmpty || !level.docs.isEmpty
        List {
            if screen.archived {
                Text("Current files — not as they were in this chat")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }
            if docs.listRead.isUpdating(hasRows: hasRows) {
                LoadUpdating()
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }
            if let failure = docs.listRead.failure {
                LoadWarnings(failure) { await docs.refresh() }
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }
            #if os(macOS)
            rows(level, entries: entries, showingFavorites: showingFavorites)   // a section there adds room and a line above its first row
            #else
            Section { rows(level, entries: entries, showingFavorites: showingFavorites) }
                .listSectionSeparator(.hidden)
            #endif
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.elevated)
        .overlay {
            if docs.listRead.isPending(hasRows: hasRows) {
                LoadPending("Loading documents…")
            } else if docs.listRead.isEmpty(hasRows: hasRows) {
                if showingFavorites {
                    ContentUnavailableView("No favorites yet", systemImage: "star",
                                           description: Text("Star a document to find it here."))
                } else {
                    ContentUnavailableView {
                        Label(folder.isEmpty ? "No documents yet." : "This folder is empty.", systemImage: "doc.text")
                    } actions: {
                        if !screen.archived {
                            Button("New document", action: newDocument).compactPrimary()
                        }
                    }
                }
            }
        }
        .alert(favoriteProblem ?? "", isPresented: Binding(get: { favoriteProblem != nil },
                                                            set: { if !$0 { favoriteProblem = nil } })) {
            Button("OK", role: .cancel) { favoriteProblem = nil }
        }
        .archiveDocumentSheet(selection: $archiveSelection, problem: $archiveProblem, docs: docs,
                              client: instances.client, open: { screen.openDocument($0) })
        .confirmLeavingArchive($leavingArchive) { changeIntake($0, out: true, trash: $1) }
        .confirmationDialog(Text("Keep Folder in Archive", tableName: "DocumentArchive"),
                            isPresented: Binding(get: { keepingFolder != nil }, set: { if !$0 { keepingFolder = nil } }),
                            titleVisibility: .visible, presenting: keepingFolder) { pending in
            Button { setArchiveFolder(pending.path, keep: true) } label: {
                Text("Keep Folder in Archive", tableName: "DocumentArchive")
            }
        } message: { pending in
            Text("New documents in this folder will be seen at once by \(pending.readers).", tableName: "DocumentArchive")
        }
        .promptPageRename($renameTarget) { target, title in
            guard canRename, let path = target.path else { return }
            Task {
                if !(await docs.rename(path, title: title, updating: instances)) {
                    renameProblem = docs.error?.message
                }
            }
        }
        .alert("Could not rename document", isPresented: Binding(
            get: { renameProblem != nil }, set: { if !$0 { renameProblem = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: { Text(renameProblem ?? "") }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await docs.refresh()
        }
        // The root's name is the segment above it (SidePanel): only a folder has a title of its own
        .uxScreen("documents")
        .navigationTitle(folder.isEmpty ? "" : (folder as NSString).lastPathComponent)
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            #if os(macOS)
            if folder.isEmpty {
                InspectorActions {
                    newButton
                    if offersFavorites { favoritesButton }
                    archiveFolderMenu
                    sortMenu(order)
                }
            } else {
                InspectorHeader(title: (folder as NSString).lastPathComponent, width: pageWidth,
                                buttons: screen.archived ? 0 : 1, menus: docs.list?.archive == nil ? 1 : 2,
                                symbol: "chevron.left", label: "Back", action: { dismiss() }) {
                    newButton
                    archiveFolderMenu
                    sortMenu(order)
                }
            }
            #else
            ToolbarItem(placement: .primaryAction) { newButton }
            if offersFavorites {
                ToolbarItem(placement: .primaryAction) { favoritesButton }
            }
            if docs.list?.archive != nil {
                ToolbarItem(placement: .primaryAction) { archiveFolderMenu }
            }
            ToolbarItem(placement: .primaryAction) { sortMenu(order) }
            #endif
        }
        #if os(macOS)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        .inspectorPage()
        #endif
    }

    @ViewBuilder
    private func rows(_ level: DocsTree.Level, entries: [DocEntry], showingFavorites: Bool) -> some View {
        ForEach(level.folders) { entry in
            let row = NavigationLink(value: DocumentsPanel.Route.folder(entry.path)) {
                DocRow(name: entry.name, folder: true, bytes: entry.bytes, date: entry.latest,
                       inChat: entry.inChat, changed: folderChanged(entry.path, in: entries),
                       comments: entry.openComments, count: entry.count, tooBig: false)
            }
            .docRow()
            if docs.list?.archive != nil {
                row.contextMenu { archiveFolderAction(entry.path) }
            } else {
                row
            }
        }
        ForEach(level.docs) { entry in
            let canFavorite = !screen.archived && entry.favoriteSupported
            let canPin = !screen.archived && instances.docPinsSupported
            NavigationLink(value: DocumentsPanel.Route.doc(entry.path)) {
                DocRow(name: showingFavorites ? entry.favoriteTitle : entry.title,
                       folder: false, bytes: entry.bytes,
                       date: entry.mtime, inChat: entry.inChat,
                       changed: docs.listConfirmed && instances.pageMarks.isNew(docs.instance, doc: entry),
                       comments: entry.openComments, count: nil,
                       tooBig: entry.tooBig, favorite: entry.favorite,
                       toggleFavorite: canFavorite ? { toggleFavorite(entry) } : nil,
                       pinned: instances.isPinned(docs.instance, document: entry.path),
                       filePath: entry.title != (entry.path as NSString).lastPathComponent ? entry.path : nil)
            }
            .docRow()
            #if os(macOS)
            .help(entry.path)
            #endif
            // Download without opening it: right-click (or long-press) the row, or swipe it on a phone.
            .contextMenu {
                Button { saver.download(entry.path, from: docs) } label: {
                    Label("Download…", systemImage: "arrow.down.doc")
                }
                if canRename { renameAction(entry) }
                if canFavorite { favoriteAction(entry) }
                if canPin { DocPinButton(instance: docs.instance, path: entry.path) }
                archiveDocumentActions(entry.path)
            }
            #if os(iOS)
            .swipeActions(edge: .leading) {
                Button { saver.download(entry.path, from: docs) } label: {
                    Label("Download", systemImage: "arrow.down.doc")
                }
                .tint(Color.brand)
                if canRename { renameAction(entry).tint(Color.brand) }
                if canFavorite { favoriteAction(entry).tint(Color.brand) }
                if canPin { DocPinButton(instance: docs.instance, path: entry.path).tint(Color.brand) }
            }
            #endif
        }
    }

    private func folderChanged(_ folderPath: String, in entries: [DocEntry]) -> Bool {
        guard docs.listConfirmed else { return false }
        let prefix = folderPath + "/"
        return entries.contains { $0.path.hasPrefix(prefix) && instances.pageMarks.isNew(docs.instance, doc: $0) }
    }

    private func renameAction(_ entry: DocEntry) -> some View {
        PageRenameButton {
            renameTarget = PageRenameTarget(instance: docs.instance, path: entry.path, title: entry.title)
        }
    }

    private var favoritesButton: some View {
        Button {
            favoritesOnly.toggle()
        } label: {
            Image(systemName: favoritesOnly ? "star.fill" : "star")
        }
        .accessibilityLabel("Favorites")
        .accessibilityAddTraits(favoritesOnly ? .isSelected : [])
        #if os(macOS)
        .help("Favorites")
        #endif
    }

    private func favoriteAction(_ entry: DocEntry) -> some View {
        Button { toggleFavorite(entry) } label: {
            Label(DocRow.favoriteLabel(entry.favorite), systemImage: entry.favorite ? "star.fill" : "star")
        }
    }

    private func toggleFavorite(_ entry: DocEntry) {
        Task {
            if let error = await docs.setFavorite(path: entry.path, on: !entry.favorite) {
                favoriteProblem = error.message
            }
        }
    }

    @ViewBuilder
    private var archiveFolderMenu: some View {
        if docs.list?.archive != nil {
            Menu {
                archiveFolderAction(folder)
            } label: {
                Label { Text("Archive", tableName: "DocumentArchive") } icon: { Image(systemName: "archivebox") }
            }
        }
    }

    @ViewBuilder
    private func archiveFolderAction(_ path: String) -> some View {
        if let archive = docs.list?.archive, archive.byItself == true {
            let enters = archive.folderEnters(path)
            intakeAction(ArchiveIntakeTarget(instance: docs.instance, kind: .folder, path: path), enters: enters,
                         leave: Text("Leave Folder Out of the Archive…", tableName: "DocumentArchive"),
                         letIn: Text("Let Folder into the Archive", tableName: "DocumentArchive"))
        } else if let archive = docs.list?.archive {
            let kept = archive.folders.contains(path)
            Button {
                guard keepingFolder == nil else { return }
                if !kept, let readers = archive.readers, !readers.isEmpty {
                    keepingFolder = (path, readers.map(\.instance).formatted(.list(type: .and)))
                } else {
                    setArchiveFolder(path, keep: !kept)
                }
            } label: {
                if kept {
                    Text("Stop Keeping Folder", tableName: "DocumentArchive")
                } else {
                    Text("Keep Folder in Archive", tableName: "DocumentArchive")
                }
            }
        }
    }

    @ViewBuilder
    private func archiveDocumentActions(_ path: String) -> some View {
        let archive = docs.list?.archive
        let standing = archive?.standing(of: path)
        if archive?.byItself != true || standing == .inArchive || standing == .folderLeftOut {
            DocumentArchiveButton(path: path, docs: docs, selection: $archiveSelection, problem: $archiveProblem)
        }
        if archive?.byItself == true, standing != .folderLeftOut {
            let leftOut = archive?.leftOut?.contains { $0.kind == .document && $0.path == path } == true
            intakeAction(ArchiveIntakeTarget(instance: docs.instance, kind: .document, path: path), enters: !leftOut,
                         leave: Text("Leave Out of the Archive…", tableName: "DocumentArchive"),
                         letIn: Text("Let into the Archive", tableName: "DocumentArchive"))
        }
    }

    private func intakeAction(_ target: ArchiveIntakeTarget, enters: Bool, leave: Text, letIn: Text) -> some View {
        Button {
            if !enters {
                changeIntake(target, out: false)
            } else if docs.list?.archive?.holds(target) == true {
                leavingArchive = target
            } else {                                                  // nothing is there: nothing to ask
                changeIntake(target, out: true)
            }
        } label: { enters ? leave : letIn }
        .disabled(changingIntake)
    }

    private func changeIntake(_ target: ArchiveIntakeTarget, out: Bool, trash: Bool = false) {
        guard !changingIntake else { return }
        changingIntake = true
        Task {
            defer { changingIntake = false }
            do {
                _ = try await instances.client.leaveOutOfArchive(instance: target.instance, kind: target.kind,
                                                                 path: target.path, out: out, trash: trash)
            } catch {
                archiveProblem = APIError.from(error)?.message
            }
            await docs.refresh()
        }
    }

    private func setArchiveFolder(_ path: String, keep: Bool) {
        Task {
            do {
                _ = try await instances.client.setArchiveFolder(docs.instance, folder: path, keep: keep)
                await docs.refresh()
            } catch {
                archiveProblem = APIError.from(error)?.message
            }
        }
    }

    private func sortMenu(_ order: DocsTree.Sort) -> some View {
        Menu {
            Picker("Sort by", selection: Binding(get: { order }, set: { new in
                if new == order { ascending.toggle() } else {
                    sort = new.rawValue
                    ascending = new.firstAscending
                }
            })) {
                Text("Name").tag(DocsTree.Sort.name)
                Text("Size").tag(DocsTree.Sort.size)
                Text("Modified").tag(DocsTree.Sort.modified)
            }
            Button(ascending ? "Reverse (now ascending)" : "Reverse (now descending)") { ascending.toggle() }
        } label: {
            Image(systemName: "arrow.up.arrow.down")
        }
        .accessibilityLabel("Sort")
        #if os(macOS)
        .help("Sort")
        #endif
    }

    /// New document on its own button, beside Sort: inside the sort menu nobody found it once a folder held anything.
    @ViewBuilder
    private var newButton: some View {
        if !screen.archived {
            Button(action: newDocument) { Image(systemName: "doc.badge.plus") }
                .accessibilityLabel("New document")
                #if os(macOS)
                .help("New document")
                #endif
        }
    }
}

extension View {
    /// A row of the panel: on its surface, with the system's chevron, split by a hairline.
    fileprivate func docRow() -> some View {
        listRowBackground(Color.clear)
            .listRowSeparatorTint(Color.hairline)
    }
}

struct DocRow: View {
    let name: String
    let folder: Bool
    let bytes: Int
    let date: Date?
    let inChat: Bool
    /// Changed since the operator last looked.
    var changed = false
    let comments: Int
    let count: Int?
    let tooBig: Bool
    var favorite = false
    var toggleFavorite: (() -> Void)? = nil
    /// Pinned to the sidebar (§10.5.2).
    var pinned = false
    var filePath: String? = nil
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    @Environment(\.dynamicTypeSize) private var typeSize

    private var details: String {
        var parts: [String] = []
        if let filePath { parts.append(filePath) }
        if let count { parts.append(count == 1 ? String(localized: "1 document") : String(localized: "\(count) documents")) }
        parts.append(DocsTree.size(bytes))
        if let date { parts.append(Stamp.short(date)) }
        if tooBig { parts.append(String(localized: "too big to show")) }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        let large = typeSize.isAccessibilitySize
        HStack(alignment: large ? .firstTextBaseline : .center, spacing: Design.Space.s12) {
            Image(systemName: folder ? "folder" : "doc.text")
                .foregroundStyle(Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack(spacing: Design.Space.s4) {
                    Text(name)
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(large ? nil : 1)
                        .truncationMode(.middle)
                    if changed {
                        Circle().fill(Color.brand).frame(width: 7, height: 7)
                            .accessibilityLabel("changed since you looked")
                    } else if inChat {
                        Circle().strokeBorder(Color.brand, lineWidth: 1.5).frame(width: 7, height: 7)
                            .accessibilityLabel("changed in this chat")
                    }
                    if pinned {
                        Image(systemName: "pin.fill").font(.caption2).foregroundStyle(Color.textSecondary)
                            .accessibilityLabel("pinned to the sidebar")
                    }
                }
                Text(details)
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                if large { commentCount }
            }
            Spacer(minLength: 0)
            if !large { commentCount }
            if let toggleFavorite {
                Button(action: toggleFavorite) {
                    Image(systemName: favorite ? "star.fill" : "star")
                        .foregroundStyle(favorite ? Color.brand : Color.secondary)
                        .padding(Design.Space.s8)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(Self.favoriteLabel(favorite))
            } else if favorite {
                Image(systemName: "star.fill")
                    .foregroundStyle(Color.brand)
                    .accessibilityLabel("Favorite")
            }
        }
        .frame(minHeight: 44)
        // The hairline starts under the name, whatever else the row holds.
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] + iconWidth + Design.Space.s12 }
        .accessibilityElement(children: toggleFavorite == nil ? .combine : .contain)
    }

    static func favoriteLabel(_ favorite: Bool) -> LocalizedStringKey {
        favorite ? "Remove from Favorites" : "Add to Favorites"
    }

    @ViewBuilder
    private var commentCount: some View {
        if comments > 0 {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "text.bubble")
                Text("\(comments)")
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.brand)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(comments) open comments")
        }
    }
}

/// A new document in the folder shown: its name (`q4/plan` makes the subfolder too); it opens once made.
struct NewDocumentSheet: View {
    let folder: String
    var created: (String) -> Void
    @Environment(DocumentsStore.self) private var docs
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var problem: String?
    @State private var busy = false
    @FocusState private var focused: Bool

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: Design.Space.s12) {
                TextField(folder.isEmpty ? "Document name" : "Document name in \(folder)/", text: $name)
                    .onSubmit { if !name.trimmingCharacters(in: .whitespaces).isEmpty && !busy { create() } }
                    .autocorrectionDisabled()
                    .textFieldStyle(.plain)
                    .foregroundStyle(Color.textPrimary)
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                    .focused($focused)
                    .padding(Design.Space.s12)
                    .elevatedBlock()
                if let problem { Text(problem).font(.footnote).foregroundStyle(Color.danger) }
                Spacer(minLength: 0)
            }
            .padding(Design.Space.gutter)
            .uxScreen("document.new")
            .navigationTitle("New document")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Create") { create() }
                        .keyboardShortcut(.defaultAction)
                        .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty || busy)
                }
            }
            .onAppear { focused = true }
        }
        .sheetFrame(minHeight: 220)
        .staysThroughQuit()
        .presentationDetents([.medium])
    }

    private func create() {
        busy = true
        Task {
            let title = (name as NSString).lastPathComponent
            switch await docs.save(path: name, text: "# \(title)\n", sha: "none", dir: folder.isEmpty ? nil : folder) {
            case .saved(let answer):
                dismiss()
                created(answer.path)
            case .stale(let conflict):
                problem = conflict.message
            case .refused(let error):
                problem = error.message
            case .cancelled:
                break
            }
            busy = false
        }
    }
}

/// Pin to Sidebar / Unpin from Sidebar for one document (§10.5.2), as an artifact's PinButton: the sidebars of every
/// device list it under Pinned. Not its favorite star (§10.5.1), which marks it in this instance's Documents only.
struct DocPinButton: View {
    let instance: String
    let path: String
    @Environment(InstancesStore.self) private var store

    var body: some View {
        let pinned = store.isPinned(instance, document: path)
        Button {
            Task { await store.setDocPin(instance, path: path, pinned: !pinned) }
        } label: {
            Label(pinned ? "Unpin from Sidebar" : "Pin to Sidebar", systemImage: pinned ? "pin.slash" : "pin")
        }
    }
}

import CoreTransferable
import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

struct DocumentArchiveScreen: View {
    let client: APIClient
    let open: (SidebarPin) -> Void
    let unavailable: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var path: [String]
    @State private var archive: DocumentArchive?
    @State private var query = ""
    @State private var read = ReadState()
    @State private var generation = 0
    @State private var preparingExport = false
    @State private var showingExporter = false
    @State private var exportFile: ArchiveZIP?
    @State private var exportProblem: String?

    init(client: APIClient, initialDocumentID: String? = nil, open: @escaping (SidebarPin) -> Void,
         unavailable: @escaping () -> Void) {
        self.client = client
        self.open = open
        self.unavailable = unavailable
        _path = State(initialValue: initialDocumentID.map { [$0] } ?? [])
    }

    var body: some View {
        NavigationStack(path: $path) {
            VStack(spacing: 0) {
                LoadWarnings(read.failure, retry: refresh)
                    .padding(.horizontal, Design.Space.gutter)
                if let exportProblem {
                    Text(exportProblem)
                        .foregroundStyle(Color.warning)
                        .padding(Design.Space.gutter)
                }
                if let archive {
                    let groups = archive.grouped(matching: query)
                    List {
                        ForEach(groups.sections) { group in
                            Section {
                                rows(group.documents)
                            } header: {
                                Text(group.title)
                            }
                        }
                        if !groups.trash.isEmpty {
                            Section {
                                rows(groups.trash)
                            } header: {
                                Text("Trash", tableName: "DocumentArchive")
                            }
                        }
                        if groups.sections.isEmpty && groups.trash.isEmpty {
                            if archive.documents.isEmpty {
                                Text("No documents in the archive yet.", tableName: "DocumentArchive")
                            } else {
                                Text("No matching documents.", tableName: "DocumentArchive")
                            }
                        }
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) {
                        backupFooter(archive.backup)
                    }
                } else if read.isPending(hasRows: false) {
                    ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    Spacer()
                }
            }
            .background(Color.canvas)
            .navigationTitle(Text("Document Archive", tableName: "DocumentArchive"))
            .uxSearchable(text: $query, prompt: Text("Search title or path", tableName: "DocumentArchive"))
            .refreshable { await refresh() }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button { preparingExport = true } label: {
                        Label {
                            Text("Export Archive…", tableName: "DocumentArchive")
                        } icon: {
                            Image(systemName: "square.and.arrow.up")
                        }
                    }
                    .disabled(preparingExport || exportFile != nil || archive?.documents.isEmpty != false)
                }
                ToolbarItem(placement: .primaryAction) {
                    Button { Task { await refresh() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
                }
            }
            .navigationDestination(for: String.self) { id in
                ArchivedDocumentView(id: id, client: client, open: open, changed: refresh, closeArchive: { dismiss() })
            }
        }
        .sheetFrame(minWidth: 620, minHeight: 640)
        .safeAreaBar(edge: .bottom) {
            if preparingExport {
                DocumentStatus(text: String(localized: "Preparing the archive…", table: "DocumentArchive"),
                               color: Color.textSecondary)
            }
        }
        .task {
            _ = try? ArchiveZIP.folder()
            await refresh()
        }
        .task(id: preparingExport) {
            if preparingExport { await prepareExport() }
        }
        .fileExporter(isPresented: $showingExporter, item: exportFile, contentTypes: [.zip],
                      defaultFilename: String(localized: "SHAFT archive", table: "DocumentArchive")) { result in
            if case .failure(let error) = result { exportProblem = APIError.from(error)?.message }
            clearExport()
        } onCancellation: {
            clearExport()
        }
    }

    private func prepareExport() async {
        exportProblem = nil
        guard let folder = try? ArchiveZIP.folder() else { preparingExport = false; return }
        let url = folder.appending(path: "\(UUID().uuidString).zip")
        defer {
            preparingExport = false
            if exportFile?.url != url { try? FileManager.default.removeItem(at: url) }
        }
        do {
            try await client.downloadArchive(to: url)
            try Task.checkCancellation()
            exportFile = ArchiveZIP(url: url)
            showingExporter = true
        } catch {
            guard !Task.isCancelled, let failure = APIError.from(error) else { return }
            exportProblem = failure.status == 404
                ? String(localized: "Update SHAFT on the server to export the archive.", table: "DocumentArchive")
                : failure.message
        }
    }

    private func clearExport() {
        if let exportFile { try? FileManager.default.removeItem(at: exportFile.url) }
        exportFile = nil
    }

    private func rows(_ documents: [ArchivedDocument]) -> some View {
        ForEach(documents) { doc in
            NavigationLink(value: doc.id) {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(doc.title).font(.headline).foregroundStyle(Color.textPrimary)
                    Text(verbatim: "\(doc.instance) · \(doc.path)")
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
            archive = result
            read.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            if APIError.from(error)?.status == 404 {
                unavailable()
                dismiss()
            } else {
                read.fail(error)
            }
        }
    }
}

private struct ArchiveZIP: Transferable {
    let url: URL

    /// Where the ZIPs wait to be saved. The system may still be copying one after this screen has closed, so closing
    /// removes nothing: one that was never removed goes the next time, once it is an hour old.
    static func folder() throws -> URL {
        let files = FileManager.default
        let folder = files.temporaryDirectory.appending(path: "ArchiveExport")
        try files.createDirectory(at: folder, withIntermediateDirectories: true)
        for old in try files.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.contentModificationDateKey])
        where try old.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate ?? .now
            < .now.addingTimeInterval(-3600) {
            try? files.removeItem(at: old)
        }
        return folder
    }

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(exportedContentType: .zip) { (archive: ArchiveZIP) in
            SentTransferredFile(archive.url)
        }
    }
}

struct ArchivedDocumentView: View {
    let id: String
    let client: APIClient
    let open: (SidebarPin) -> Void
    let changed: () async -> Void
    var closeArchive: (() -> Void)? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var detail: ArchivedDocumentDetail?
    @State private var pages: [String] = []
    @State private var read = ReadState()
    @State private var history = false
    @State private var confirmingDelete = false
    @State private var opening = false
    @State private var writing = false
    @State private var writeProblem: String?
    @State private var generation = 0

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
        .background(Color.canvas)
        .navigationTitle(detail?.document.title ?? String(localized: "Archived Document", table: "DocumentArchive"))
        .toolbar {
            if let closeArchive {
                ToolbarItem(placement: .confirmationAction) { Button("Done", action: closeArchive).disabled(writing) }
            }
            if let doc = detail?.document {
                ToolbarItem(placement: .primaryAction) { actions(doc).disabled(writing) }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .task(id: opening) {
            guard opening else { return }
            defer { opening = false }
            await load(openLive: true)
        }
        .sheet(isPresented: $history) { DocumentHistory(archiveID: id, client: client) }
        .confirmationDialog(Text("Delete for Good?", tableName: "DocumentArchive"),
                            isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button(role: .destructive) { change(.delete) } label: {
                Text("Delete for Good", tableName: "DocumentArchive")
            }
        } message: {
            Text("Every version will be deleted. Backups made before keep it until they expire, normally within four weeks.", tableName: "DocumentArchive")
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
                Divider()
                DocumentVersionView(pages: pages, marked: false)
                    .environment(\.openURL, ChatLink.action(instance: nil, open: nil))
                    .textSelection(.enabled)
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

    private func actions(_ doc: ArchivedDocument) -> some View {
        Menu {
            Button { history = true } label: {
                Label { Text("Versions", tableName: "DocumentArchive") } icon: { Image(systemName: "clock.arrow.circlepath") }
            }
            Button { Task { await load() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
            Divider()
            if doc.trashed == nil {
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
        let request = generation
        do {
            let result = try await client.archiveDoc(id)
            let source = result.text
            let rendered = await Task.detached(priority: .userInitiated) {
                DocumentVersionText.cleanPages(source)
            }.value
            guard request == generation, !Task.isCancelled else { return }
            pages = rendered
            detail = result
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

    private func change(_ action: ArchiveChange) {
        guard !writing else { return }
        writing = true
        writeProblem = nil
        Task {
            defer { writing = false }
            do {
                _ = try await client.changeArchiveDoc(id, action: action)
                generation += 1
                if action == .delete {
                    await changed()
                    dismiss()
                } else {
                    detail = nil
                    read.reset()
                    await load()
                    await changed()
                }
            } catch {
                writeProblem = APIError.from(error)?.message
            }
        }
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

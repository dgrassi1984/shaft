import SHAFTKit
import SwiftUI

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
    @State private var saver = DocumentSaver()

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
            .background(Color.canvas)
            .navigationTitle(Text("Document Archive", tableName: "DocumentArchive"))
            .uxSearchable(text: $query, prompt: Text("Search title or path", tableName: "DocumentArchive"))
            .refreshable { await refresh() }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                #if os(macOS)
                // A sheet on the Mac shows one primary action only, of a group too: the two are one item.
                ToolbarItem(placement: .primaryAction) { HStack { actions }.fixedSize() }
                #else
                ToolbarItemGroup(placement: .primaryAction) { actions }
                #endif
            }
            .navigationDestination(for: String.self) { id in
                ArchivedDocumentView(id: id, client: client, open: open, changed: refresh, closeArchive: { dismiss() })
            }
        }
        .sheetFrame(minWidth: 620, minHeight: 640)
        .task { await refresh() }
        .task(id: preparingExport) {
            if preparingExport { await prepareExport() }
        }
        .documentExport(saver)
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
        Button { Task { await refresh() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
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
    @State private var confirmingLead = false
    @State private var confirmingRelease = false
    @State private var waiting: ArchivedWaitingText?
    @State private var opening = false
    @State private var writing = false
    @State private var writeProblem: String?
    @State private var said: String?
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
            if let detail {
                ToolbarItem(placement: .primaryAction) { actions(detail).disabled(writing) }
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
        .sheet(item: $waiting) { selected in
            ArchiveWaitingPreview(id: id, waiting: selected.id, client: client, writing: $writing,
                                  writeProblem: $writeProblem, change: change)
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
                            isPresented: $confirmingLead, titleVisibility: .visible) {
            Button { change(.lead) } label: { Text("Make This Version Count", tableName: "DocumentArchive") }
        } message: {
            Text("The instance will work on a copy. Its changes become versions when it finishes. Where you both changed the same words, yours stay.", tableName: "DocumentArchive")
        }
        .confirmationDialog(Text("Follow the Instance's File Again?", tableName: "DocumentArchive"),
                            isPresented: $confirmingRelease, titleVisibility: .visible) {
            Button { change(.release) } label: { Text("Follow the Instance's File Again", tableName: "DocumentArchive") }
        } message: {
            Text("The instance’s file gets the current version. The archive will follow that file again.", tableName: "DocumentArchive")
        }
        .safeAreaBar(edge: .bottom) {
            if let said { DocumentStatus(text: said, color: Color.textSecondary) }
        }
        .task(id: said) {
            guard said != nil else { return }
            try? await Task.sleep(for: .seconds(6))
            if !Task.isCancelled { said = nil }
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
                if detail.canLead && !doc.waiting.isEmpty {
                    Divider()
                    waitingTexts(doc.waiting)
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

    private func waitingTexts(_ texts: [ArchivedWaitingText]) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Waiting Texts", tableName: "DocumentArchive").font(.headline)
            ForEach(texts) { text in
                Button {
                    writeProblem = nil
                    waiting = text
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(text.at, format: .dateTime.day().month().year().hour().minute())
                            Text(text.why).foregroundStyle(Color.textSecondary)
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
            if doc.trashed == nil {
                if detail.canLead && doc.file != "deleted" {
                    if doc.leads {
                        Button { confirmingRelease = true } label: {
                            Text("Follow the Instance's File Again", tableName: "DocumentArchive")
                        }
                    } else {
                        Button { confirmingLead = true } label: {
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
        said = nil
        Task {
            defer { writing = false }
            do {
                let result = try await client.changeArchiveDoc(id, action: action)
                waiting = nil
                generation += 1
                if action == .delete {
                    await changed()
                    dismiss()
                } else {
                    detail = nil
                    read.reset()
                    await load()
                    await changed()
                    said = result.said
                }
            } catch {
                writeProblem = APIError.from(error)?.message
            }
        }
    }
}

private struct ArchiveWaitingPreview: View {
    let id: String
    let waiting: String
    let client: APIClient
    @Binding var writing: Bool
    @Binding var writeProblem: String?
    let change: (ArchiveChange) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var diff: String?
    @State private var read = ReadState()
    @State private var confirmingDiscard = false

    var body: some View {
        NavigationStack {
            VStack(spacing: Design.Space.s8) {
                LoadWarnings(read.failure) { await load() }
                if let diff {
                    ScrollView {
                        Group {
                            if diff.isEmpty {
                                Text("No line differences.", tableName: "DocumentArchive")
                                    .foregroundStyle(Color.textSecondary)
                            } else {
                                DocumentDiff(text: diff)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .readingColumn()
                        .padding(.vertical, Design.Space.s12)
                    }
                    .readingTextSize()
                    HStack {
                        Button { change(.accept(waiting: waiting)) } label: {
                            Text("Take This Text", tableName: "DocumentArchive")
                        }
                        Button(role: .destructive) { confirmingDiscard = true } label: {
                            Text("Discard", tableName: "DocumentArchive")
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
                    Text(writeProblem).foregroundStyle(Color.warning)
                }
            }
            .padding(.bottom, Design.Space.s8)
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
        .confirmationDialog(Text("Discard This Text?", tableName: "DocumentArchive"),
                            isPresented: $confirmingDiscard, titleVisibility: .visible) {
            Button(role: .destructive) { change(.discard(waiting: waiting)) } label: {
                Text("Discard", tableName: "DocumentArchive")
            }
        }
        .task { await load() }
    }

    private func load() async {
        do {
            let result = try await client.archiveWaiting(id, waiting: waiting)
            let comparison = await Task.detached(priority: .userInitiated) {
                DocumentChanges.lineDiff(before: result.now, after: result.text)
            }.value
            guard !Task.isCancelled else { return }
            diff = comparison
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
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

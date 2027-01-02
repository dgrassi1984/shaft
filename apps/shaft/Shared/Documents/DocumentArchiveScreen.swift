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
    @State private var sharing: ArchiveShareTarget?
    @State private var editingSection = false
    @State private var sectionToRename: DocumentArchive.Section?
    @State private var sectionTitle = ""
    @State private var sectionToDelete: DocumentArchive.Section?
    @State private var savingSection = false
    @State private var sectionProblem: String?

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
                    let emptySections = archive.canShare == true && query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? archive.sections.filter { section in !groups.sections.contains { $0.id == section.id } }
                        : []
                    List {
                        ForEach(groups.sections) { group in
                            Section {
                                rows(group.documents)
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
                                rows(groups.trash)
                            } header: {
                                Text("Trash", tableName: "DocumentArchive")
                            }
                        }
                        if groups.sections.isEmpty && groups.trash.isEmpty && emptySections.isEmpty {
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
                ArchivedDocumentView(id: id, client: client, open: open, changed: refresh,
                                     closeArchive: { dismiss() }, canShare: archive.map { $0.canShare == true })
            }
        }
        .sheetFrame(minWidth: 620, minHeight: 640)
        .staysThroughQuit()
        .task { await refresh() }
        .task(id: preparingExport) {
            if preparingExport { await prepareExport() }
        }
        .documentExport(saver)
        .sheet(item: $sharing) { target in
            ArchiveSharingSheet(client: client, target: target, changed: refresh)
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
        if archive?.canShare == true {
            Menu {
                Button { sharing = .whole } label: {
                    Text("Who can see the whole archive", tableName: "DocumentArchive")
                }
                Button { editSection(nil) } label: { Text("New Section…", tableName: "DocumentArchive") }
            } label: {
                Label { Text("Archive actions", tableName: "DocumentArchive") } icon: { Image(systemName: "ellipsis.circle") }
            }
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
    let changed: @MainActor () async -> Void
    var closeArchive: (() -> Void)? = nil
    var canShare: Bool? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var detail: ArchivedDocumentDetail?
    @State private var pages: [String] = []
    @State private var read = ReadState()
    @State private var history = false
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
        .sheet(item: $waiting) { selected in
            ArchiveWaitingPreview(
                id: id, waiting: selected.id, client: client, writing: $writing, writeProblem: $writeProblem,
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
                            if let by = text.by, !by.isEmpty {
                                Text("Written by \(by)", tableName: "DocumentArchive")
                            }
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
                    dismiss()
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

private struct ArchiveWaitingPreview: View {
    let id: String
    let waiting: String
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
                    if let by = comparison.detail.by, !by.isEmpty {
                        Text("Written by \(by)", tableName: "DocumentArchive")
                    }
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

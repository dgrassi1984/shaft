import SHAFTKit
import SwiftUI

struct ArchivedDocumentView: View {
    let id: String
    let client: APIClient
    let open: (SidebarPin) -> Void
    let changed: @MainActor () async -> Void
    let deleted: () -> Void
    let canSort: Bool
    let canShare: Bool
    let topics: [String]
    let titles: [String: String]
    let sections: [String: DocumentArchive.Section]
    let pass: Int

    @Environment(\.archiveVisible) private var visible
    @State private var detail: ArchivedDocumentDetail?
    @State private var pages: [String] = []
    @State private var read = ReadState()
    @State private var history = false
    @State private var editingLabels = false
    @State private var linking: ArchiveLinkRequest?
    @State private var moving = false
    @State private var sharing: ArchiveShareTarget?
    @State private var saver = DocumentSaver()
    @State private var changingTopic = false
    @State private var detailsExpanded = false
    @State private var revealDetails = 0
    @State private var confirmingDelete = false
    @State private var leadSHA: String?
    @State private var confirmingRelease = false
    @State private var waiting: ArchivedWaitingText?
    @State private var opening = false
    @State private var writing = false
    @State private var writeProblem: String?
    @State private var resultMessage: String?
    /// Moved to the trash from here: the way back stays in sight until this page is left or something else is done.
    @State private var trashedHere = false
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
        .modifier(ArchivePageTitle {
            if let detail { actions(detail).disabled(writing) }
        })
        .refreshable { await load() }
        .task { await load() }
        // While it is being opened, that request reads it anyway, and must be the last one to do its work.
        // One slower than the time between two is left to end: begun again each time, it never would.
        .onChange(of: pass) { reloadVisible() }
        .onChange(of: visible) { reloadVisible() }
        .task(id: opening) {
            guard opening else { return }
            defer { opening = false }
            await load(openLive: true)
        }
        .sheet(isPresented: $changingTopic) {
            if let doc = detail?.document {
                ArchiveTopicSheet(client: client, document: doc, topics: topics) {
                    await load()
                    await changed()
                }
            }
        }
        .documentExport(saver)
        .sheet(item: $sharing) { target in
            ArchiveSharingSheet(client: client, target: target, changed: changed)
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
            if trashedHere, detail == nil || detail?.document.trashed != nil {
                ArchiveTrashedBar { change(.untrash) }.disabled(writing)
            } else if let resultMessage {
                DocumentStatus(text: resultMessage, color: Color.textSecondary)
            }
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
        return ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s24) {
                    VStack(alignment: .leading, spacing: Design.Space.s12) {
                        Text(doc.shownTitle).archiveHeading()
                        metadata(doc)
                    }
                    if doc.file == "gone" || doc.file == "deleted" || doc.trashed != nil || doc.leads
                        || doc.problem != nil || doc.movedTo != nil || (detail.canLead && !doc.waiting.isEmpty) {
                        notices(detail)
                    }
                    archiveText(detail)
                        .environment(\.openURL, ChatLink.action(instance: nil, open: nil))
                    details(detail)
                        .id("details")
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
            .onChange(of: revealDetails) { proxy.scrollTo("details", anchor: .top) }
        }
        .readingTextSize()
    }

    private func metadata(_ doc: ArchivedDocument) -> some View {
        let source = String(localized: "from \(doc.instance)", table: "DocumentArchive")
        let day = archiveDay(doc.at, calendar: .current)
        let updated = String(localized: "updated \(day)", table: "DocumentArchive")
        return FlowLayout(spacing: Design.Space.s8) {
            if canSort, doc.trashed == nil {
                Button { changingTopic = true } label: {
                    topicChip(doc.topic.map { Text($0) } ?? Text("No topic", tableName: "DocumentArchive"))
                }
                .buttonStyle(.plain)
                .disabled(writing)
                .accessibilityHint(Text("Change Topic…", tableName: "DocumentArchive"))
            } else if let topic = doc.topic {
                topicChip(Text(topic))
            }
            Text(verbatim: "\(source) · \(updated)")
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, Design.Space.s8)
        }
        .font(.subheadline)
        .foregroundStyle(Color.textSecondary)
    }

    private func topicChip(_ title: Text) -> some View {
        title.padding(.horizontal, Design.Space.s12)
            .padding(.vertical, Design.Space.s8)
            .background(Color.hairline.opacity(0.55), in: Capsule())
    }

    private func notices(_ detail: ArchivedDocumentDetail) -> some View {
        let doc = detail.document
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            archiveFileStatus(doc.file)
            if doc.trashed != nil { Text("In the Trash", tableName: "DocumentArchive") }
            if doc.leads { Text("This version counts. The instance works on a copy.", tableName: "DocumentArchive") }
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
            if detail.canLead && !doc.waiting.isEmpty {
                waitingTexts(doc.waiting)
            }
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
    }

    private func details(_ detail: ArchivedDocumentDetail) -> some View {
        DisclosureGroup(isExpanded: $detailsExpanded) {
            VStack(alignment: .leading, spacing: Design.Space.s12) {
                if detail.canLabel {
                    ArchiveLabelsBlock(labels: detail.document.labels) { editingLabels = true }
                        .disabled(writing)
                    ArchiveLinksBlock(links: detail.links, titles: titles, remove: removeLink)
                        .disabled(writing)
                }
                LabeledContent {
                    Text(detail.document.path).textSelection(.enabled)
                } label: { Text("Path", tableName: "DocumentArchive") }
            }
            .padding(.top, Design.Space.s8)
        } label: { Text("Details", tableName: "DocumentArchive") }
    }

    private func reloadVisible() {
        if visible, !writing, !opening, reading == 0 { Task { await load() } }
    }

    @ViewBuilder
    private func archiveText(_ detail: ArchivedDocumentDetail) -> some View {
        if detail.canLabel {
            let (heading, text) = AgentMarkdown.splitTitle(detail.text, title: detail.document.shownTitle)
            ArchiveSelectionPage(text: text, heading: heading, sha: detail.document.sha, pages: pages) { anchor, sha in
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
        return archiveMenu {
            if doc.trashed == nil, canSort {
                Button { changingTopic = true } label: { Text("Change Topic…", tableName: "DocumentArchive") }
            }
            if doc.file == "there" {
                Button { opening = true } label: { Text("Open Document", tableName: "DocumentArchive") }
                    .disabled(opening)
            }
            if !detail.links.isEmpty {
                Button {
                    detailsExpanded = true
                    revealDetails += 1
                } label: { Text("Linked Documents", tableName: "DocumentArchive") }
            }
            Button { history = true } label: {
                Label { Text("Versions", tableName: "DocumentArchive") } icon: { Image(systemName: "clock.arrow.circlepath") }
            }
            Divider()
            if canShare {
                if let section = sections[doc.section] {
                    Button { sharing = .section(section) } label: { Text("Who Can See This Document", tableName: "DocumentArchive") }
                }
            }
            Button { saver.save(Data(detail.text.utf8), name: doc.shownTitle + ".md") } label: {
                Text("Download…", tableName: "DocumentArchive")
            }
            .disabled(saver.file != nil)
            Menu {
                if doc.trashed == nil, canSort {
                    Button { changeWorking(!doc.working) } label: {
                        if doc.working { Text("Not a Working Note", tableName: "DocumentArchive") }
                        else { Text("Move to Working Notes", tableName: "DocumentArchive") }
                    }
                }
                if canShare {
                    Button { moving = true } label: { Text("Move to Section…", tableName: "DocumentArchive") }
                }
                if detail.canLabel {
                    Button { editingLabels = true } label: { Text("Edit Labels…", tableName: "DocumentArchive") }
                    Button {
                        writeProblem = nil
                        linking = .document
                    } label: { Text("Link to Document…", tableName: "DocumentArchive") }
                }
                if doc.trashed == nil, detail.canLead, doc.file != "deleted" {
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
                Button { Task { await load() } } label: { Text("Refresh", tableName: "DocumentArchive") }
            } label: { Text("More", tableName: "DocumentArchive") }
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
        }
    }

    private func changeWorking(_ working: Bool) {
        guard !writing else { return }
        writing = true
        writeProblem = nil
        Task {
            defer { writing = false }
            do {
                _ = try await client.setArchiveWorking(id, working: working)
                await load()
                await changed()
            } catch {
                writeProblem = APIError.from(error)?.message
            }
        }
    }

    private func load(openLive: Bool = false) async {
        generation += 1
        reading += 1
        defer { reading -= 1 }
        let request = generation
        do {
            let result = try await client.archiveDoc(id)
            let source = AgentMarkdown.splitTitle(result.text, title: result.document.shownTitle).text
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
            var held = true
            defer { if held { writing = false } }
            do {
                _ = try await client.changeArchiveDoc(id, action: action, sha: sha)
                if action == .trash {                            // the way back is there at once, not after the page is read again
                    writing = false
                    held = false
                }
                waiting = nil
                generation += 1
                trashedHere = action == .trash
                if action == .delete {
                    await changed()
                    deleted()
                } else {
                    detail = nil
                    read.reset()
                    await load()
                    await changed()
                    if action != .trash { resultMessage = archiveChangeMessage(action) }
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

private struct ArchiveTrashedBar: View {
    let undo: () -> Void

    var body: some View {
        HStack(spacing: Design.Space.s16) {
            Text("Document moved to the trash.", tableName: "DocumentArchive")
                .foregroundStyle(Color.textPrimary)
            Button(action: undo) { Text("Undo", tableName: "DocumentArchive").fontWeight(.semibold) }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
        }
        .padding(.leading, Design.Space.s16)
        .padding(.trailing, Design.Space.s8)
        .padding(.vertical, Design.Space.s8)
        .glassEffect(.regular, in: .rect(cornerRadius: Design.Radius.card, style: .continuous))
        .padding(.horizontal, Design.Space.s16)
        .padding(.bottom, Design.Space.s12)
        .frame(maxWidth: .infinity)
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

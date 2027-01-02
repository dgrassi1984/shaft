import SHAFTKit
import SwiftUI

struct DocumentHistory: View {
    private enum Preview: Hashable { case document, changes }

    private enum Source {
        case live(path: String, docs: DocumentsStore)
        case archive(id: String, client: APIClient)
    }

    private let source: Source

    init(path: String, docs: DocumentsStore) {
        source = .live(path: path, docs: docs)
    }

    init(archiveID: String, client: APIClient) {
        source = .archive(id: archiveID, client: client)
    }

    @Environment(\.dismiss) private var dismiss
    @State private var versions: [DocumentVersion]?
    @State private var selected: Int?
    @State private var detail: DocumentVersionDetail?
    /// The version's text as drawn, with its changes from the one before.
    @State private var drawn: DocumentVersionText?
    @State private var preview = Preview.document
    @State private var showsChanges = true
    @State private var confirming = false
    @State private var restoring = false
    @State private var versionsRead = ReadState()
    @State private var restoreProblem: String?
    @State private var previewProblem: String?
    /// The version before could not be read: the text is shown without its changes.
    @State private var beforeProblem: String?
    /// A retry is the selection asked for again: one task at a time reads it, and a new one ends the last.
    @State private var attempt = 0

    var body: some View {
        NavigationStack {
            VStack(spacing: Design.Space.s8) {
                if let versions {
                    if versionsRead.isEmpty(hasRows: !versions.isEmpty) {
                        Text("No versions.").padding()
                    } else if !versions.isEmpty {
                        if versionsRead.isUpdating(hasRows: true) { LoadUpdating() }
                        List(versions) { version in
                            Button { selected = version.id } label: { row(version) }
                                .buttonStyle(.plain)
                                .disabled(restoring)
                        }
                        .frame(maxHeight: 200)
                    }
                } else if versionsRead.isPending(hasRows: false) {
                    LoadPending("Loading document history…")
                }
                LoadWarnings(versionsRead.failure) { await loadVersions() }
                    .padding(.horizontal, Design.Space.s16)
                if let detail, let drawn, detail.version.id == selected {
                    Picker("Preview", selection: $preview) {
                        Text("Document").tag(Preview.document)
                        Text("Changes").tag(Preview.changes)
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal, Design.Space.s16)
                    if preview == .document { changesBar(detail, drawn) }
                    ScrollView {
                        Group {
                            switch preview {
                            case .document:
                                let marked = showsChanges ? drawn.marked : nil
                                DocumentVersionView(pages: marked ?? drawn.clean, marked: marked != nil)
                                    .environment(\.openURL, ChatLink.action(instance: nil, open: nil))
                                    .textSelection(.enabled)
                            case .changes:
                                if detail.changes.isEmpty {
                                    Text(detail.first ? "No earlier version." : "No changes.")
                                        .foregroundStyle(Color.textSecondary)
                                } else {
                                    DocumentDiff(text: detail.changes)
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .readingColumn()
                        .padding(.vertical, Design.Space.s12)
                    }
                    .id(detail.version.id)
                    .readingTextSize()
                    if case .live(_, let docs) = source, versionsRead.confirmed, detail.version.id != versions?.first?.id {
                        Button("Restore this version", role: .destructive) { confirming = true }
                            .disabled(restoring || docs.loading)
                    }
                } else if selected != nil && previewProblem == nil {
                    LoadPending("Loading document version…")
                }
                LoadWarnings(previewProblem) { attempt += 1 }
                    .padding(.horizontal, Design.Space.s16)
                if let restoreProblem {
                    Text(restoreProblem).foregroundStyle(Color.danger).padding(.horizontal, Design.Space.s16)
                }
                if restoring { ProgressView().controlSize(.small) }
            }
            .padding(.bottom, Design.Space.s8)
            .background(Color.canvas)
            .uxScreen("document.history")
            .navigationTitle("Document history")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }.disabled(restoring)
                }
            }
        }
        .sheetFrame()
        #if os(macOS)
        .frame(minWidth: 620, minHeight: 640)               // the version's text under the list, not a few lines of it
        #endif
        .interactiveDismissDisabled(restoring)
        .confirmationDialog("Restore this version?", isPresented: $confirming, titleVisibility: .visible) {
            Button("Restore this version", role: .destructive) { restore() }
        }
        .task { await loadVersions() }
        .task(id: [selected ?? -1, attempt]) { await loadSelection() }
    }

    /// The switch between the text with its changes and the clean one, and what the text cannot show.
    @ViewBuilder
    private func changesBar(_ detail: DocumentVersionDetail, _ drawn: DocumentVersionText) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if detail.first {
                Text("No earlier version.").foregroundStyle(Color.textSecondary)
            } else if let beforeProblem {
                LoadWarnings(beforeProblem) { attempt += 1 }
            } else if detail.changes.isEmpty {
                Text("Only line endings or the last line break changed.").foregroundStyle(Color.textSecondary)
            } else if drawn.marked == nil {
                Text("The changes cannot be shown in the text of this version. See Changes.")
                    .foregroundStyle(Color.textSecondary)
            } else {
                Toggle(isOn: $showsChanges) {
                    Text(drawn.count == 1 ? "Show 1 change" : "Show \(drawn.count) changes")
                }
                .toggleStyle(.switch)
                .controlSize(.small)
                .accessibilityHint("Added text is underlined, removed text is struck through")
                if drawn.unseen, showsChanges {
                    Text("Some edits do not show in the text, such as spacing or Markdown syntax. See Changes.")
                        .foregroundStyle(Color.textSecondary)
                }
            }
        }
        .font(.footnote)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, Design.Space.s16)
    }

    private func row(_ version: DocumentVersion) -> some View {
        HStack(alignment: .top) {
            Image(systemName: selected == version.id ? "checkmark.circle.fill" : "circle")
                .accessibilityHidden(true)
            VStack(alignment: .leading) {
                Text(version.at, format: .dateTime.day().month().year().hour().minute())
                Text(version.by == "operator" ? String(localized: "You") : version.by)
                    .font(.subheadline)
                Text("+\(version.added) −\(version.removed) lines").font(.caption)
                if version.id == versions?.first?.id {
                    Text("Current version").font(.caption)
                }
            }
            Spacer(minLength: 0)
        }
        .foregroundStyle(Color.textPrimary)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected == version.id ? .isSelected : [])
    }

    private func loadVersions() async {
        do {
            let rows: [DocumentVersion]
            switch source {
            case .live(let path, let docs): rows = try await docs.versions(path: path)
            case .archive(let id, let client): rows = try await client.archiveVersions(id).versions
            }
            guard !Task.isCancelled else { return }
            versions = rows
            selected = rows.first?.id
            versionsRead.succeed()
        } catch {
            if !Task.isCancelled { versionsRead.fail(error) }
        }
    }

    private func loadSelection() async {
        detail = nil
        drawn = nil
        previewProblem = nil
        beforeProblem = nil
        guard let selected else { return }
        do {
            let version = try await loadVersion(selected)
            guard !Task.isCancelled, self.selected == selected else { return }
            let before = version.first ? nil : await textBefore(selected)
            guard !Task.isCancelled, self.selected == selected else { return }
            let labels = DocumentChanges.Labels(
                imageAdded: String(localized: "Image added"), imageRemoved: String(localized: "Image removed"),
                lineAdded: String(localized: "Line added"), lineRemoved: String(localized: "Line removed"),
                restyled: String(localized: "Format changed"))
            let text = version.text
            let work = Task.detached(priority: .userInitiated) {
                DocumentVersionText.of(text, before: before, labels: labels)
            }
            let drawn = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
            guard !Task.isCancelled, self.selected == selected else { return }
            self.drawn = drawn
            detail = version
        } catch {
            if !Task.isCancelled, self.selected == selected { previewProblem = APIError.from(error)?.message }
        }
    }

    /// The text of the version before, the one `changes` compares with: the next in the list, which
    /// leaves out only deletions, and the server calls a version after one of those the first.
    private func textBefore(_ id: Int) async -> String? {
        guard let versions, let at = versions.firstIndex(where: { $0.id == id }), at + 1 < versions.count else {
            beforeProblem = String(localized: "The version before this one is no longer kept.")
            return nil
        }
        do {
            return try await loadVersion(versions[at + 1].id).text
        } catch {
            if !Task.isCancelled, selected == id { beforeProblem = APIError.from(error)?.message }
            return nil
        }
    }

    private func loadVersion(_ version: Int) async throws -> DocumentVersionDetail {
        switch source {
        case .live(let path, let docs): try await docs.version(path: path, id: version)
        case .archive(let id, let client): try await client.archiveVersion(id, version: version)
        }
    }

    private func restore() {
        guard case .live(let path, let docs) = source, !restoring, let current = versions?.first, let selected,
              selected != current.id, detail?.version.id == selected else { return }
        restoring = true
        restoreProblem = nil
        Task {
            defer { restoring = false }
            if await docs.restore(path: path, id: selected, sha: current.sha) {
                dismiss()
            } else if let error = docs.error {
                restoreProblem = error.message
                if error.code == "stale" {
                    self.selected = nil
                    detail = nil
                    drawn = nil
                    versionsRead.reset()
                    await loadVersions()
                }
            }
        }
    }
}

struct DocumentDiff: View {
    let text: String

    var body: some View {
        ScrollView(.horizontal) {
            CodeColours().highlightCode(text, language: "diff")
                .font(Design.Text.code)
                .foregroundStyle(Color.textPrimary)
                .textSelection(.enabled)
                .padding(Design.Space.s12)
        }
        .sidewaysFade()
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
        .clipShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
    }
}

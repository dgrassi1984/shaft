import SHAFTKit
import SwiftUI

struct DocumentHistory: View {
    private enum Preview: Hashable { case document, changes }

    let path: String
    let docs: DocumentsStore

    @Environment(\.dismiss) private var dismiss
    @State private var versions: [DocumentVersion]?
    @State private var selected: Int?
    @State private var detail: DocumentVersionDetail?
    @State private var preview = Preview.document
    @State private var confirming = false
    @State private var restoring = false
    @State private var versionsRead = ReadState()
    @State private var restoreProblem: String?
    @State private var previewProblem: String?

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
                if let detail, detail.version.id == selected {
                    Picker("Preview", selection: $preview) {
                        Text("Document").tag(Preview.document)
                        Text("Changes").tag(Preview.changes)
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal, Design.Space.s16)
                    ScrollView {
                        Group {
                            switch preview {
                            case .document:
                                MarkdownText(source: detail.text)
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
                    if versionsRead.confirmed, detail.version.id != versions?.first?.id {
                        Button("Restore this version", role: .destructive) { confirming = true }
                            .disabled(restoring || docs.loading)
                    }
                } else if selected != nil && previewProblem == nil {
                    LoadPending("Loading document version…")
                }
                LoadWarnings(previewProblem) { await loadSelection() }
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
        .task(id: selected) { await loadSelection() }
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
            let rows = try await docs.versions(path: path)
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
        previewProblem = nil
        guard let selected else { return }
        do {
            let version = try await docs.version(path: path, id: selected)
            guard !Task.isCancelled, self.selected == selected else { return }
            detail = version
        } catch {
            if !Task.isCancelled, self.selected == selected { previewProblem = APIError.from(error)?.message }
        }
    }

    private func restore() {
        guard !restoring, let current = versions?.first, let selected,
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

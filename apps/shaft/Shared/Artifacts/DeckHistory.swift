import SHAFTKit
import SwiftUI
import WebKit

struct DeckHistory: View {
    let page: ArtifactPage
    let rules: WKContentRuleList
    let artifacts: ArtifactsStore
    let initialSlide: String?
    let writable: Bool

    @Environment(\.dismiss) private var dismiss
    @State private var versions: [DeckVersion]?
    @State private var selected: Int?
    @State private var preview: DeckState?
    @State private var previewPage: ArtifactPage?
    @State private var jump: DeckJump?
    @State private var position: DeckPosition?
    @State private var confirming = false
    @State private var restoring = false
    @State private var versionsRead = ReadState()
    @State private var previewRead = ReadState()
    @State private var restoreProblem: String?

    private var live: String? { versions?.first?.version }

    private var selectedVersion: String? {
        guard let versions, let selected, versions.indices.contains(selected) else { return nil }
        return versions[selected].version
    }

    private var previewSlide: String? {
        guard let preview else { return nil }
        return [position?.slide, initialSlide].compactMap { $0 }.first { preview.order.contains($0) }
            ?? preview.order.first
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let versions {
                    if versionsRead.isEmpty(hasRows: !versions.isEmpty) {
                        Text("No earlier versions.", tableName: "Deck").padding()
                    } else if !versions.isEmpty {
                        if versionsRead.isUpdating(hasRows: true) { LoadUpdating() }
                        List(Array(versions.enumerated()), id: \.offset) { index, version in
                            Button {
                                selected = index
                            } label: {
                                HStack(alignment: .top) {
                                    Image(systemName: selected == index ? "checkmark.circle.fill" : "circle")
                                    VStack(alignment: .leading) {
                                        Text(version.at, format: .dateTime.day().month().year().hour().minute())
                                        Text(version.by == "operator" ? String(localized: "You", table: "Deck") : version.by)
                                            .font(.subheadline)
                                        if index == 0 {
                                            Text("Current version", tableName: "Deck").font(.caption)
                                        }
                                        if !version.slides.isEmpty {
                                            Text("Slides changed: \(version.slides.joined(separator: ", "))", tableName: "Deck")
                                                .font(.caption)
                                        }
                                    }
                                    Spacer()
                                }
                                .foregroundStyle(.primary)
                                .contentShape(Rectangle())
                                .accessibilityElement(children: .combine)
                            }
                            .buttonStyle(.plain)
                            .disabled(restoring)
                        }
                        .frame(maxHeight: 200)
                    }
                } else if versionsRead.isPending(hasRows: false) {
                    LoadPending("Loading deck history…")
                }
                LoadWarnings(versionsRead.failure) { await loadVersions() }
                    .padding(.horizontal)
                if let preview, let previewPage, preview.version == selectedVersion {
                    ArtifactWebView(page: previewPage, rules: rules, openLink: { _ in },
                                    deckState: preview, deckHTMLVersion: preview.version, deckJump: jump,
                                    onDeckMessage: { message in
                        if case .view(let current, _) = message { position = current }
                    }, deckCapabilities: DeckCapabilities(edit: false, history: false, google: false))
                    .id(preview.version)
                } else if selected != nil && previewRead.isPending(hasRows: false) {
                    LoadPending("Loading deck version…")
                }
                LoadWarnings(previewRead.failure) { await loadPreview() }
                    .padding(.horizontal)
                if let restoreProblem {
                    Text(restoreProblem).foregroundStyle(.secondary).textSelection(.enabled).padding()
                }
                if let preview, preview.version == selectedVersion, writable, versionsRead.confirmed, live != nil {
                    HStack {
                        Button(String(localized: "Restore this slide", table: "Deck")) {
                            if let slide = previewSlide { restore(slide: slide) }
                        }
                        .disabled(previewSlide == nil)
                        Button(String(localized: "Restore the whole deck", table: "Deck"), role: .destructive) {
                            confirming = true
                        }
                        if restoring { ProgressView().controlSize(.small) }
                    }
                    .disabled(restoring)
                    .padding()
                }
            }
            .uxScreen("deck.history")
            .navigationTitle(Text("Deck history", tableName: "Deck"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(String(localized: "Done", table: "Deck")) { dismiss() }
                        .disabled(restoring)
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 700, minHeight: 560)
        #endif
        .interactiveDismissDisabled(restoring)
        .confirmationDialog(Text("Restore this version of the whole deck?", tableName: "Deck"),
                            isPresented: $confirming, titleVisibility: .visible) {
            Button(String(localized: "Restore the whole deck", table: "Deck"), role: .destructive) {
                restore(slide: nil)
            }
        }
        .task { await loadVersions() }
        .task(id: selectedVersion) {
            previewRead.reset()
            await loadPreview()
        }
    }

    private func loadVersions() async {
        do {
            let rows = try await artifacts.deckVersions(slug: page.slug)
            guard !Task.isCancelled else { return }
            versions = rows
            selected = rows.isEmpty ? nil : (selected ?? 0)
            versionsRead.succeed()
        } catch {
            if !Task.isCancelled { versionsRead.fail(error) }
        }
    }

    private func loadPreview() async {
        guard let version = selectedVersion else { return }
        position = nil
        preview = nil
        do {
            let state = try await artifacts.deckVersion(slug: page.slug, version: version)
            guard !Task.isCancelled, selectedVersion == version else { return }
            guard let embedded = ArtifactWebView.embedding(state, in: page) else {
                previewRead.fail(String(localized: "Could not open this deck version.", table: "Deck"))
                return
            }
            previewPage = embedded
            jump = initialSlide.map { DeckJump(slide: $0) }
            preview = state
            previewRead.succeed()
        } catch {
            if !Task.isCancelled, selectedVersion == version { previewRead.fail(error) }
        }
    }

    private func restore(slide: String?) {
        guard writable, !restoring, let live, let version = selectedVersion, preview?.version == version else { return }
        restoring = true
        restoreProblem = nil
        Task {
            defer { restoring = false }
            do {
                _ = try await artifacts.restoreDeck(slug: page.slug, version: version, slide: slide, live: live)
                dismiss()
            } catch APIError.server(409, let refusal) where refusal.code == "changed" {
                selected = nil
                preview = nil
                restoreProblem = refusal.message
                versionsRead.reset()
                await loadVersions()
            } catch {
                restoreProblem = APIError.from(error)?.message ?? String(localized: "The deck cannot be edited right now.", table: "Deck")
            }
        }
    }
}

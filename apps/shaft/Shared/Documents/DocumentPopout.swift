import SHAFTKit
import SwiftUI

/// A read-only document in a Mac window or an iPhone or iPad sheet, with Download and Copy Markdown.
/// The pop out polls one path in its own store every 3 s. A deleted document shows "Could not open it".
/// After any other failure, it retries on the next tick.
struct DocumentPopoutPage: View {
    let path: String
    let docs: DocumentsStore
    var follows = true
    @State private var saver = DocumentSaver()
    @State private var retries = 0

    private var doc: DocumentDetail? { docs.open?.path == path ? docs.open : nil }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.turn) {
                if let doc {
                    if doc.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Text("(empty)").foregroundStyle(Color.textSecondary)
                    } else {
                        MarkdownText(source: doc.text)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                } else if let error = docs.error {
                    ContentUnavailableView {
                        Label(error.code == "too_big" ? "Too big to show" : "Could not open it",
                              systemImage: "doc.questionmark")
                    } description: {
                        Text(error.message)
                    } actions: {
                        if error.code == "too_big" {
                            Button("Download…") { saver.download(path, from: docs) }
                        } else {
                            Button("Try again") { retries += 1 }
                        }
                    }
                } else {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, Design.Space.s24)
                }
            }
            .readingColumn()
            .padding(.vertical, Design.Space.s16)
        }
        .readingTextSize()
        .background(Color.canvas.ignoresSafeArea())
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                if let doc {
                    Button { Clipboard.copy(doc.text) } label: { Label("Copy Markdown", systemImage: "doc.on.doc") }
                        .help("Copy Markdown")
                }
                Button { saver.download(path, from: docs) } label: { Label("Download…", systemImage: "arrow.down.doc") }
                    .help("Download")
                    .disabled(saver.fetching != nil)
            }
        }
        .documentSaver(saver)
        .task(id: path) {
            guard follows else { return }
            while !Task.isCancelled {
                await docs.followDocument(path)
                do {
                    try await Task.sleep(for: .seconds(3))
                } catch {
                    break
                }
            }
        }
        .task(id: retries) { if retries > 0 { await docs.followDocument(path) } }
    }
}

/// Download in an artifact's pop out: the page as it is shown, one self-contained HTML file whose own policy lets it
/// load and send nothing (artifacts.py), saved as `<slug>.html`.
struct ArtifactDownloadButton: View {
    let slug: String
    let artifacts: ArtifactsStore
    let saver: DocumentSaver

    var body: some View {
        let page = artifacts.open.flatMap { $0.slug == slug ? $0 : nil }
        Button {
            Task {
                if let html = await artifacts.downloadHTML(slug: slug) {
                    saver.save(Data(html.utf8), name: "\(slug).html")
                }
            }
        } label: {
            Label("Download…", systemImage: "arrow.down.doc")
        }
        .help("Download")
        .disabled(page == nil)
    }
}

#if os(iOS)
/// The iPhone's and iPad's pop out of a document: a page sheet with a store of its own, with Full Screen.
struct DocumentPopout: View {
    let path: String
    @Environment(\.dismiss) private var dismiss
    @State private var fullScreen = false
    @State private var store: DocumentsStore

    init(path: String, docs: DocumentsStore) {
        self.path = path
        _store = State(initialValue: docs.sibling())
    }

    var body: some View {
        NavigationStack {
            page(follows: true).toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button { fullScreen = true } label: {
                        Label("Full Screen", systemImage: "arrow.up.left.and.arrow.down.right")
                    }
                }
            }
        }
        .fullScreenCover(isPresented: $fullScreen) {
            NavigationStack {
                page(follows: false).toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button { fullScreen = false } label: {
                            Label("Close full screen", systemImage: "arrow.down.right.and.arrow.up.left")
                        }
                    }
                }
            }
        }
    }

    private func page(follows: Bool) -> some View {
        DocumentPopoutPage(path: path, docs: store, follows: follows)
            .navigationTitle((path as NSString).lastPathComponent)
            .navigationBarTitleDisplayMode(.inline)
    }
}
#endif

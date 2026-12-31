import SHAFTKit
import SwiftUI

/// Download an artifact as a PDF, a self-contained HTML page, or the original Word file with optional comments.
struct ArtifactDownloadMenu: View {
    let slug: String
    let artifacts: ArtifactsStore
    let deck: DeckHost
    let saver: DocumentSaver

    var body: some View {
        let page = artifacts.open?.slug == slug ? artifacts.open : nil
        let loaded = page != nil
        let word = loaded ? page?.word : artifacts.list?.artifacts.first(where: { $0.slug == slug })?.word
        Menu {
            Button { deck.downloadPDF(saver) } label: {
                Text("PDF…", tableName: "Deck")
            }
            .disabled(!loaded || !deck.canPrint || deck.makingPDF)
            if let word {
                Button {
                    saver.downloadWord(slug: slug, name: word, comments: false, from: artifacts)
                } label: {
                    Text("Download Word File", tableName: "Deck")
                }
                .disabled(!loaded || saver.fetching != nil)
                Button {
                    saver.downloadWord(slug: slug, name: word, comments: true, from: artifacts)
                } label: {
                    Text("Download with Comments", tableName: "Deck")
                }
                .disabled(saver.fetching != nil || page?.threads.contains(where: { $0.state == "open" }) != true)
            } else {
                Button {
                    Task {
                        if let html = await artifacts.downloadHTML(slug: slug) {
                            saver.save(Data(html.utf8), name: "\(slug).html")
                        }
                    }
                } label: {
                    Text("Web Page (HTML)…", tableName: "Deck")
                }
                .disabled(!loaded)
            }
        } label: {
            Label { Text("Download", tableName: "Deck") } icon: { Image(systemName: "arrow.down.doc") }
        }
        .menuOrder(.fixed)
        .help(Text("Download", tableName: "Deck"))
    }
}

/// Open in Browser: the artifact in the web UI's Artifacts tab (`/i/<instance>/artifacts?a=<slug>`), where the
/// browser runs it in its sandboxed frame and saves the files it offers (an Excel export) as any page's downloads.
/// The web UI answers on the tailnet only: a Mac paired at its own loopback (SHAFT_WEB_LOCAL) has no page to open,
/// so the button is not there.
struct ArtifactBrowserButton: View {
    let instance: String
    let slug: String
    @Environment(InstancesStore.self) private var store
    @Environment(\.openURL) private var openURL

    var body: some View {
        if let url = store.client.credential.artifactBrowserURL(instance: instance, slug: slug) {
            Button { openURL(url) } label: {
                Label("Open in Browser", systemImage: "safari")
            }
            .help("Open in Browser")
        }
    }
}

#if os(iOS)
struct DocumentPopout: View {
    let path: String
    let archived: Bool
    /// Opens with the find bar (⌘F in the side panel).
    var startsFind = false
    @Binding var revealThread: String?
    var hasQuotes: () -> Bool
    var reply: (String) -> Void
    var deleted: () -> Void
    /// A link in the page to another document or an artifact: the pop out closes and the chat opens it.
    var openDocument: (String) -> Void = { _ in }
    @Environment(\.dismiss) private var dismiss
    @State private var fullScreen = false
    @State private var closePopout = false
    @State private var store: DocumentsStore
    @State private var saver = DocumentSaver()

    init(path: String, docs: DocumentsStore, archived: Bool, startsFind: Bool = false,
         revealThread: Binding<String?> = .constant(nil), hasQuotes: @escaping () -> Bool,
         reply: @escaping (String) -> Void, deleted: @escaping () -> Void,
         openDocument: @escaping (String) -> Void = { _ in }) {
        self.path = path
        self.archived = archived
        self.startsFind = startsFind
        _revealThread = revealThread
        self.hasQuotes = hasQuotes
        self.reply = reply
        self.deleted = deleted
        self.openDocument = openDocument
        _store = State(initialValue: docs.sibling())
    }

    var body: some View {
        NavigationStack {
            page(active: !fullScreen).toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                if UIDevice.current.userInterfaceIdiom != .pad {
                    ToolbarItem(placement: .primaryAction) {
                        Button { fullScreen = true } label: {
                            Label("Full Screen", systemImage: "arrow.up.left.and.arrow.down.right")
                        }
                    }
                }
            }
        }
        .fullScreenCover(isPresented: $fullScreen, onDismiss: {
            if closePopout { dismiss() }
        }) {
            NavigationStack {
                page(active: true).toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button { fullScreen = false } label: {
                            Label("Close full screen", systemImage: "arrow.down.right.and.arrow.up.left")
                        }
                    }
                }
            }
        }
    }

    private func page(active: Bool) -> some View {
        DocumentDetailView(path: path, actions: DocumentActions(archived: archived, revealThread: $revealThread, hasQuotes: hasQuotes, reply: {
            reply($0)
            close()
        }, openDocument: {
            openDocument($0)
            close()
        }), popout: true, active: active, startsFind: startsFind, onDelete: {
            deleted()
            close()
        })
        .environment(store)
        .environment(saver)
        .documentSaver(saver)
    }

    private func close() {
        if fullScreen {
            closePopout = true
            fullScreen = false
        } else {
            dismiss()
        }
    }
}
#endif

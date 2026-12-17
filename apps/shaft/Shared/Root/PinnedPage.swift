import SHAFTKit
import SwiftUI

/// A pinned artifact or document over the whole detail pane, where the chat shows (`SidebarPlace.page`), with what its
/// pop out offers: the page and its comments, zoom, print, PDF, download, open in the browser, a deck presented, a
/// document's editor, its modes and its comments beside it. The page has stores of its own, as a pop out window does,
/// and follows the instance's changes while it shows.
struct PinnedPage: View {
    let pin: SidebarPin
    /// A document's Reply / + Quote: the passage quoted in the instance's chat, which then shows.
    let reply: (_ text: String, _ path: String) -> Void
    /// A link in the page to another artifact or document: shown here in its place.
    let open: (SidebarPin) -> Void
    /// The document was deleted: the pane goes back to the chat.
    let close: () -> Void
    @Environment(InstancesStore.self) private var store

    var body: some View {
        Group {
            if let path = pin.path {
                PinnedDocument(client: store.client, instance: pin.instance, path: path, reply: reply, open: open,
                               close: close)
            } else {
                PinnedArtifact(client: store.client, instance: pin.instance, slug: pin.slug)
            }
        }
        .id(pin.id)
    }
}

/// An artifact over the pane: its own store, loaded and followed every 3 s as the pop out window's, and marked seen at
/// the version shown (the pinned row's dot).
private struct PinnedArtifact: View {
    let slug: String
    @State private var artifacts: ArtifactsStore
    @Environment(InstancesStore.self) private var store
    #if os(macOS)
    @State private var renameTarget: ArtifactRenameTarget?
    private var canRename: Bool { artifacts.list?.canRename == true }
    @Environment(\.openWindow) private var openWindow
    @State private var deck = DeckHost()
    @State private var saver = DocumentSaver()
    #endif

    init(client: APIClient, instance: String, slug: String) {
        self.slug = slug
        _artifacts = State(initialValue: ArtifactsStore(client: client, instance: instance))
    }

    var body: some View {
        page
            .task {
                store.trackArtifactTitles(in: artifacts)
                await artifacts.refresh()
                await artifacts.load(slug)
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(3)) } catch { break }
                    await artifacts.follow()
                }
            }
            .onChange(of: artifacts.open?.version, initial: true) {
                if let page = artifacts.open, page.slug == slug {
                    ArtifactsSeen.shared.mark(artifacts.instance, slug: slug, version: page.version)
                }
            }
    }

    #if os(macOS)
    /// As the Artifact window (ArtifactWindow): the page with its comments, its actions in the toolbar and the menus.
    /// A deck is presented in that window, at full screen, as the inspector's Present does.
    private var page: some View {
        let title = ArtifactPageView.title(of: slug, in: artifacts)
        return VStack(spacing: 0) {
            ArtifactPageView(slug: slug, artifacts: artifacts, commentOnSelection: true, deck: deck,
                             onDeckMessage: { deck.receive($0, present: presentDeck) })
            ArtifactComments(slug: slug, artifacts: artifacts, selection: nil, deck: deck)
        }
        .navigationTitle("\(title) · \(artifacts.instance)")
        .menuArtifact(deck, printable: artifacts.open?.slug == slug && deck.canPrint, saver: saver,
                      zoom: artifacts.zoomPage(slug))
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                ArtifactPinButton(slug: slug, title: title, artifacts: artifacts)
                Button {
                    openWindow(id: ArtifactWindowRef.windowID, value: ArtifactWindowRef(instance: artifacts.instance, slug: slug))
                } label: { Label("Open in New Window", systemImage: "macwindow.badge.plus") }
                    .help("Open in New Window")
                ArtifactBrowserButton(instance: artifacts.instance, slug: slug)
                ArtifactDownloadButton(slug: slug, artifacts: artifacts, saver: saver)
                ArtifactPrintButton(deck: deck, loaded: artifacts.open?.slug == slug)
                    .help(Text("Print…", tableName: "Deck"))
                ArtifactPDFButton(deck: deck, loaded: artifacts.open?.slug == slug, saver: saver)
                    .help(Text("Download PDF…", tableName: "Deck"))
                if canRename || artifacts.zoomPage(slug) != nil {
                    Menu {
                        if canRename {
                            ArtifactRenameButton {
                                renameTarget = ArtifactRenameTarget(instance: artifacts.instance, slug: slug, title: title)
                            }
                        }
                        if let zoom = artifacts.zoomPage(slug) {
                            ArtifactZoomButtons(page: zoom, factor: ArtifactZoom.shared.factor(zoom))
                            Divider()
                            PrintTextSizePicker()
                        }
                    } label: {
                        if canRename { Label("Artifact actions", systemImage: "ellipsis") }
                        else { Label { Text("Zoom", tableName: "Deck") } icon: { Image(systemName: "textformat.size") } }
                    }
                }
            }
        }
        .promptArtifactRename($renameTarget) { target, title in
            guard canRename else { return }
            Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
        }
        .popoutFullScreen(present: artifacts.open?.kind == "deck" ? { presentDeck(true, false) } : nil)
        .confirmDeckExit(deck)
        .artifactPrintAlert(deck)
        .documentSaver(saver)
        .onDisappear { deck.finishLeaving(discard: false) }
    }

    private func presentDeck(_ on: Bool, _ notes: Bool) {
        guard on else { return }
        DeckPresentation.shared(instance: artifacts.instance, slug: slug, readOnly: false)
            .start(slide: deck.position?.slide, notes: notes)
        openWindow(id: ArtifactWindowRef.windowID, value: ArtifactWindowRef(instance: artifacts.instance, slug: slug))
        deck.setMode(.edit)
    }
    #else
    /// The iPhone's and iPad's pop out (ArtifactPopout), in the detail's stack.
    private var page: some View {
        ArtifactPopout(slug: slug, artifacts: artifacts, readOnly: false, embedded: true)
    }
    #endif
}

/// A document over the pane, as its pop out shows it (`popout: true`): the editor and its modes, comments beside it
/// when there is room. It can still pop out (`popsOut: true`). Its comments go to the instance's Main, as nothing else
/// names a conversation.
private struct PinnedDocument: View {
    let path: String
    let reply: (String, String) -> Void
    let open: (SidebarPin) -> Void
    let close: () -> Void
    @State private var docs: DocumentsStore
    @State private var saver = DocumentSaver()
    @Environment(InstancesStore.self) private var store

    init(client: APIClient, instance: String, path: String, reply: @escaping (String, String) -> Void,
         open: @escaping (SidebarPin) -> Void, close: @escaping () -> Void) {
        self.path = path
        self.reply = reply
        self.open = open
        self.close = close
        _docs = State(initialValue: DocumentsStore(client: client, instance: instance))
    }

    var body: some View {
        let instance = docs.instance
        DocumentDetailView(path: path, actions: DocumentActions(
            archived: false,
            hasQuotes: { [store] in !store.chat(instance, store.defaultRef(instance)).draft.quotes.isEmpty },
            reply: { reply($0, path) },
            openDocument: { open(SidebarPin.linked($0, instance: instance)) }
        ), popout: true, popsOut: true, onDelete: close)
            .environment(docs)
            .environment(saver)
            .documentSaver(saver)
            #if os(macOS)
            .popoutFullScreen()
            #endif
    }
}

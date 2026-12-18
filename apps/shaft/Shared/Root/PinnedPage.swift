import SHAFTKit
import SwiftUI

/// A pinned artifact or document over the whole detail pane, where the chat shows (`SidebarPlace.page`), and on the Mac
/// every artifact or document in a tab (`TabArea`), with what its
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
    /// The conversation it was opened from, where a document's comments go; nil: the instance's Main.
    var cid: String? = nil
    /// Opened from an earlier conversation: read only.
    var archived = false
    /// The comment thread it was opened for.
    var thread: Binding<String?> = .constant(nil)
    /// A page's title, once known and as it changes.
    var titled: (String) -> Void = { _ in }
    /// The Mac's Open in New Window, taking the tab along.
    var popOut: (() -> Void)? = nil
    @Environment(InstancesStore.self) private var store

    var body: some View {
        Group {
            if let path = pin.path {
                PinnedDocument(client: store.client, instance: pin.instance, path: path, reply: reply, open: open,
                               close: close, cid: cid, archived: archived, thread: thread, titled: titled, popOut: popOut)
            } else {
                PinnedArtifact(client: store.client, instance: pin.instance, slug: pin.slug, archived: archived,
                               thread: thread, titled: titled, popOut: popOut)
            }
        }
        .id(pin.id)
    }
}

/// An artifact over the pane: its own store, loaded and followed every 3 s as the pop out window's, and marked seen at
/// the version shown (the pinned row's dot).
private struct PinnedArtifact: View {
    let slug: String
    let archived: Bool
    let thread: Binding<String?>
    let titled: (String) -> Void
    let popOut: (() -> Void)?
    @State private var artifacts: ArtifactsStore
    @Environment(\.pageChrome) private var chrome
    @Environment(InstancesStore.self) private var store
    #if os(macOS)
    @State private var renameTarget: PageRenameTarget?
    @Environment(\.pageGuard) private var pageGuard
    @Environment(\.windowTitle) private var windowTitle
    private var canRename: Bool { artifacts.list?.canRename == true && !archived }
    @Environment(\.openWindow) private var openWindow
    @State private var deck = DeckHost()
    @State private var saver = DocumentSaver()
    #endif

    init(client: APIClient, instance: String, slug: String, archived: Bool, thread: Binding<String?>,
         titled: @escaping (String) -> Void, popOut: (() -> Void)?) {
        self.slug = slug
        self.archived = archived
        self.thread = thread
        self.titled = titled
        self.popOut = popOut
        _artifacts = State(initialValue: ArtifactsStore(client: client, instance: instance))
    }

    var body: some View {
        page
            .task {
                store.trackArtifactTitles(in: artifacts)
                async let listing: Void = artifacts.refresh()
                await artifacts.load(slug)
                await listing
            }
            // Behind another tab it waits; on screen again it asks at once.
            .task(id: chrome == .hidden) {
                guard chrome != .hidden else { return }
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(3)) } catch { break }
                    if artifacts.open != nil { await artifacts.follow() } else { await artifacts.load(slug) }
                }
            }
            .onChange(of: artifacts.open?.title) { _, title in if let title { titled(title) } }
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
                             onDeckMessage: { deck.receive($0, present: presentDeck) }, readOnly: archived)
            ArtifactComments(slug: slug, artifacts: artifacts, selection: nil, deck: deck, readOnly: archived,
                             openThread: thread)
        }
        .navigationTitle(windowTitle ?? "\(title) · \(artifacts.instance)")
        .menuArtifact(deck, printable: artifacts.open?.slug == slug && deck.canPrint, saver: saver,
                      zoom: artifacts.zoomPage(slug))
        .onAppear {
            pageGuard?.leave = { [deck] in deck.leave($0) }
            pageGuard?.holds = { [artifacts] in artifacts.open?.kind == "deck" }
        }
        .pageActions(title: title) {
                ArtifactPinButton(slug: slug, title: title, artifacts: artifacts)
                Button {
                    if let popOut { popOut(); return }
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
                            PageRenameButton {
                                renameTarget = PageRenameTarget(instance: artifacts.instance, slug: slug, title: title)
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
        .promptPageRename($renameTarget) { target, title in
            guard canRename else { return }
            Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
        }
        .popoutFullScreen(present: artifacts.open?.kind == "deck" ? { presentDeck(true, false) } : nil)
        .confirmDeckExit(deck)
        .artifactPrintAlert(deck)
        .documentSaver(saver)
        .onDisappear {
            pageGuard?.leave = nil
            pageGuard?.holds = { false }
            deck.finishLeaving(discard: false)
        }
    }

    private func presentDeck(_ on: Bool, _ notes: Bool) {
        guard on else { return }
        DeckPresentation.shared(instance: artifacts.instance, slug: slug, readOnly: archived)
            .start(slide: deck.position?.slide, notes: notes)
        openWindow(id: ArtifactWindowRef.windowID,
                   value: ArtifactWindowRef(instance: artifacts.instance, slug: slug, readOnly: archived ? true : nil))
        deck.setMode(.edit)
    }
    #else
    /// The iPhone's and iPad's pop out (ArtifactPopout), in the detail's stack.
    private var page: some View {
        ArtifactPopout(slug: slug, artifacts: artifacts, readOnly: archived, embedded: true)
    }
    #endif
}

/// A document over the pane, as its pop out shows it (`popout: true`): the editor and its modes, comments beside it
/// when there is room. It can still pop out (`popsOut: true`). Its comments go to the conversation it was opened from,
/// else to the instance's Main.
private struct PinnedDocument: View {
    let path: String
    let reply: (String, String) -> Void
    let open: (SidebarPin) -> Void
    let close: () -> Void
    let cid: String?
    let archived: Bool
    let thread: Binding<String?>
    let titled: (String) -> Void
    let popOut: (() -> Void)?
    @State private var docs: DocumentsStore
    @Environment(\.pageChrome) private var chrome
    @State private var saver = DocumentSaver()
    @Environment(InstancesStore.self) private var store

    init(client: APIClient, instance: String, path: String, reply: @escaping (String, String) -> Void,
         open: @escaping (SidebarPin) -> Void, close: @escaping () -> Void, cid: String?, archived: Bool,
         thread: Binding<String?>, titled: @escaping (String) -> Void, popOut: (() -> Void)?) {
        self.path = path
        self.reply = reply
        self.open = open
        self.close = close
        self.cid = cid
        self.archived = archived
        self.thread = thread
        self.titled = titled
        self.popOut = popOut
        _docs = State(initialValue: DocumentsStore(client: client, instance: instance, cid: cid))
    }

    var body: some View {
        let instance = docs.instance
        DocumentDetailView(path: path, actions: DocumentActions(
            archived: archived,
            openThread: thread,
            hasQuotes: { [store] in !store.chat(instance, store.defaultRef(instance)).draft.quotes.isEmpty },
            reply: { reply($0, path) },
            openDocument: { open(SidebarPin.linked($0, instance: instance)) }
        ), popout: true, popsOut: true, active: chrome != .hidden, onDelete: close, popOut: popOut, titled: titled)
            .onChange(of: cid) { _, cid in docs.cid = cid }      // opened again from another conversation
            .environment(docs)
            .environment(saver)
            .documentSaver(saver)
            #if os(macOS)
            .popoutFullScreen()
            #endif
    }
}

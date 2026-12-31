import AppKit
import SHAFTKit
import SwiftUI

/// Which artifact a window shows. Opening the same artifact again brings its window forward.
struct ArtifactWindowRef: Codable, Hashable {
    static let windowID = "artifact"
    let instance: String
    let slug: String
    var notes = false
    var readOnly: Bool? = nil
}

/// The detached artifact editor and the two windows used when presenting a deck.
struct ArtifactWindow: View {
    let ref: ArtifactWindowRef
    let main: MacState
    @Environment(\.openWindow) private var openWindow
    @Environment(InstancesStore.self) private var store
    @State private var renameTarget: PageRenameTarget?
    @State private var artifacts: ArtifactsStore
    @State private var saver = DocumentSaver()
    @State private var deck = DeckHost(pagePlaces: PagePlaces())
    @State private var session: DeckPresentation
    @State private var window: NSWindow?
    @State private var closeDelegate: DeckWindowCloseDelegate?
    @State private var fullScreen = false
    @State private var entering = false
    @State private var handledRequest: UUID?
    @State private var source = UUID()

    init(client: APIClient, ref: ArtifactWindowRef, main: MacState) {
        self.ref = ref
        self.main = main
        _artifacts = State(initialValue: ArtifactsStore(client: client, instance: ref.instance))
        _session = State(initialValue: DeckPresentation.shared(instance: ref.instance, slug: ref.slug, readOnly: ref.readOnly == true))
        if ref.notes {
            let host = DeckHost()
            host.setMode(.presenter)
            _deck = State(initialValue: host)
        }
    }

    private var isDeck: Bool { artifacts.open?.kind == "deck" }
    private var canRename: Bool { artifacts.list?.canRename == true && ref.readOnly != true }
    private var presenting: Bool { deck.mode == .present || ref.notes }

    private var title: String {
        let title = ArtifactPageView.title(of: ref.slug, in: artifacts)
        return ref.notes ? String(localized: "Presenter notes · \(title)", table: "Deck") : "\(title) · \(ref.instance)"
    }

    var body: some View {
        VStack(spacing: 0) {
            ArtifactPageView(slug: ref.slug, artifacts: artifacts, commentOnSelection: true, deck: deck,
                             deckJump: presenting && session.jump?.source != source ? session.jump : nil,
                             onDeckMessage: { message in
                deck.receive(message, present: presentDeck, moved: { position in
                    if presenting, position.mode == deck.mode {
                        session.moved(to: position.slide, from: source)
                    }
                })
            }, presenting: presenting, readOnly: ref.readOnly == true)
            if !presenting {
                ArtifactComments(slug: ref.slug, artifacts: artifacts, selection: nil, deck: deck,
                                 readOnly: ref.readOnly == true)
                    .environment(\.openCommentDocument, { @MainActor @Sendable path in
                        LinkWindows.open(path, instance: ref.instance, cid: nil, archived: ref.readOnly == true,
                                         using: openWindow)
                    })
            }
        }
        .navigationTitle(title)
        .menuArtifact(deck, printable: artifacts.open?.slug == ref.slug && !presenting, saver: saver,
                      zoom: artifacts.zoomPage(ref.slug))
        .background(WindowReader { found in
            guard let found, window !== found else { return }
            window = found
            let delegate = DeckWindowCloseDelegate(previous: found.delegate, deck: deck)
            closeDelegate = delegate
            found.delegate = delegate
            fullScreen = found.styleMask.contains(.fullScreen)
            applyRequest()
        })
        .toolbar {
            if !presenting {
                ToolbarItem(placement: .primaryAction) {
                    ArtifactBrowserButton(instance: ref.instance, slug: ref.slug)
                }
                ToolbarItem(placement: .primaryAction) {
                    ArtifactDownloadMenu(slug: ref.slug, artifacts: artifacts, deck: deck, saver: saver)
                }
                ToolbarItem(placement: .primaryAction) {
                    ArtifactPrintButton(deck: deck, loaded: artifacts.open?.slug == ref.slug)
                        .help(Text("Print…", tableName: "Deck"))
                }
                if canRename || artifacts.zoomPage(ref.slug) != nil {
                    ToolbarItem(placement: .primaryAction) {
                        Menu {
                            if canRename {
                                PageRenameButton {
                                    renameTarget = PageRenameTarget(instance: ref.instance, slug: ref.slug,
                                                                    title: ArtifactPageView.title(of: ref.slug, in: artifacts))
                                }
                            }
                            if let page = artifacts.zoomPage(ref.slug) {
                                ArtifactZoomButtons(page: page, factor: ArtifactZoom.shared.factor(page))
                                Divider()
                                PrintTextSizePicker()
                            }
                        } label: {
                            if canRename { Label("Artifact actions", systemImage: "ellipsis") }
                            else { Label { Text("Zoom", tableName: "Deck") } icon: { Image(systemName: "textformat.size") } }
                        }
                    }
                }
                ToolbarItem(placement: .primaryAction) {
                    Button(action: toggleFullScreen) {
                        Label(fullScreen ? "Exit Full Screen" : "Enter Full Screen",
                              systemImage: fullScreen ? "arrow.down.right.and.arrow.up.left"
                                                      : "arrow.up.left.and.arrow.down.right")
                    }
                    .help(fullScreen ? "Exit Full Screen" : "Enter Full Screen")
                }
            }
        }
        .docksAsTab(presenting || fullScreen ? nil : main, {
            $0.openTab(.artifact(instance: ref.instance, slug: ref.slug), archived: ref.readOnly == true)
        })
        .toolbarVisibility(deck.mode == .present ? .hidden : .automatic, for: .windowToolbar)
        .onExitCommand {
            if presenting { presentDeck(false, false) }
            else if fullScreen { window?.toggleFullScreen(nil) }
        }
        .onChange(of: session.request, initial: true) { applyRequest() }
        .onChange(of: isDeck) {
            if !ref.notes, isDeck, fullScreen, session.request == nil {
                presentDeck(true, false)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didEnterFullScreenNotification)) { note in
            guard let window, note.object as? NSWindow === window else { return }
            fullScreen = true
            let wasEntering = entering
            entering = false
            if !ref.notes, isDeck, session.request == nil {
                if wasEntering { window.toggleFullScreen(nil) }
                else { presentDeck(true, false) }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didExitFullScreenNotification)) { note in
            guard let window, note.object as? NSWindow === window else { return }
            fullScreen = false
            if !ref.notes, deck.mode == .present {
                deck.setMode(.edit)
                session.request = nil
            }
        }
        .onDisappear {
            if let window, let closeDelegate, window.delegate === closeDelegate {
                window.delegate = closeDelegate.previous
            }
            if !ref.notes, handledRequest == session.request?.id { session.request = nil }
        }
        .confirmDeckExit(deck)
        .artifactPrintAlert(deck)
        .documentSaver(saver)
        .promptPageRename($renameTarget) { target, title in
            guard canRename else { return }
            Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
        }
        .task {
            store.trackArtifactTitles(in: artifacts)
            await artifacts.refresh()
            await artifacts.load(ref.slug)
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(3))
                } catch {
                    break
                }
                await artifacts.follow()
            }
        }
    }

    private func toggleFullScreen() {
        if isDeck { presentDeck(!fullScreen, false) }
        else { window?.toggleFullScreen(nil) }
    }

    private func presentDeck(_ on: Bool, _ notes: Bool) {
        if on {
            guard !ref.notes else { return }
            let slide = deck.position?.slide
            let initial = artifacts.deckState?.skipped.contains(slide ?? "") == true ? nil : slide
            session.start(slide: initial, notes: notes)
        } else {
            session.request = nil
        }
        applyRequest()
    }

    private func applyRequest() {
        guard let window else { return }
        guard let request = session.request else {
            if ref.notes {
                window.close()
            } else if deck.mode == .present {
                deck.setMode(.edit)
                if fullScreen { window.toggleFullScreen(nil) }
            }
            return
        }
        if ref.notes {
            if !request.notes { window.close() }
            return
        }
        guard handledRequest != request.id else { return }
        handledRequest = request.id
        deck.setMode(.present)
        if request.notes {
            openWindow(id: ArtifactWindowRef.windowID,
                       value: ArtifactWindowRef(instance: ref.instance, slug: ref.slug, notes: true, readOnly: ref.readOnly))
        }
        if !fullScreen, !entering {
            entering = true
            window.toggleFullScreen(nil)
        }
    }
}

@MainActor
private final class DeckWindowCloseDelegate: NSObject, NSWindowDelegate {
    // AppKit runs window delegate dispatch on the main thread, including Objective-C forwarding.
    nonisolated(unsafe) private(set) weak var previous: (any NSWindowDelegate)?
    private let deck: DeckHost

    init(previous: (any NSWindowDelegate)?, deck: DeckHost) {
        self.previous = previous
        self.deck = deck
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard previous?.windowShouldClose?(sender) != false else { return false }
        guard deck.bridge != nil else { return true }
        // AppKit calls this for performClose (including the close button), not for application termination.
        deck.leave { [weak sender] in sender?.close() }
        return false
    }

    override nonisolated func responds(to selector: Selector!) -> Bool {
        super.responds(to: selector) || previous?.responds(to: selector) == true
    }

    override nonisolated func forwardingTarget(for selector: Selector!) -> Any? {
        if let previous, previous.responds(to: selector) { return previous }
        return super.forwardingTarget(for: selector)
    }
}

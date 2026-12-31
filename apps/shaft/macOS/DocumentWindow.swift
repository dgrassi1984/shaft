import AppKit
import SHAFTKit
import SwiftUI

/// The instance and path identify the window; the conversation it was last opened from is in `DocumentWindowOrigins`.
struct DocumentWindowRef: Codable, Hashable {
    static let windowID = "document"
    let instance: String
    let path: String
    let cid: String?
    let archived: Bool

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.instance == rhs.instance && lhs.path == rhs.path
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(instance)
        hasher.combine(path)
    }
}

/// Opening a document again brings its window forward and hands it no new value, as the value is equal. What it is opened
/// from may differ, though: its comments and saves go to the conversation it was opened from last.
@MainActor
@Observable
final class DocumentWindowOrigins {
    static let shared = DocumentWindowOrigins()
    private var latest: [DocumentWindowRef: DocumentWindowRef] = [:]

    func note(_ ref: DocumentWindowRef) { latest[ref] = ref }
    func origin(of ref: DocumentWindowRef) -> DocumentWindowRef { latest[ref] ?? ref }
}

struct DocumentWindow: View {
    let ref: DocumentWindowRef
    let store: InstancesStore
    let main: MacState
    @State private var docs: DocumentsStore
    @State private var saver = DocumentSaver()
    @State private var asks = PageGuard()
    @State private var closing: PageCloseDelegate?
    @Environment(\.openWindow) private var openWindow
    @Environment(\.dismissWindow) private var dismissWindow

    init(store: InstancesStore, ref: DocumentWindowRef, main: MacState) {
        self.ref = ref
        self.store = store
        self.main = main
        _docs = State(initialValue: DocumentsStore(client: store.client, instance: ref.instance, cid: ref.cid))
    }

    var body: some View {
        let origin = DocumentWindowOrigins.shared.origin(of: ref)
        let archived = origin.archived || store.resolve(ref.instance, ChatRef(cid: origin.cid)).isEarlier
        DocumentDetailView(path: ref.path, actions: DocumentActions(
            archived: archived,
            hasQuotes: {
                guard let screen = main.currentScreen, screen.instance == ref.instance else { return false }
                return !screen.chat.draft.quotes.isEmpty
            },
            reply: { main.replyFromDocument($0, path: ref.path, instance: ref.instance, cid: origin.cid, store: store) },
            openDocument: { path in
                // An artifact opens over the main window's pane, as a pin does; a document in a window of its own
                if ArtifactTarget.slug(of: path) != nil {
                    main.openPage(SidebarPin.linked(path, instance: ref.instance))
                    return
                }
                let other = DocumentWindowRef(instance: ref.instance, path: path, cid: origin.cid, archived: archived)
                DocumentWindowOrigins.shared.note(other)
                openWindow(id: DocumentWindowRef.windowID, value: other)
            }), popout: true, onDelete: {
                dismissWindow(id: DocumentWindowRef.windowID, value: ref)
            })
            .environment(docs)
            .environment(saver)
            .environment(store)
            .environment(\.pageGuard, asks)
            .documentSaver(saver)
            // Its close button asks as a tab's does: suggestions not sent, or a last change not saved.
            .background(WindowReader { window in
                guard let window, closing == nil else { return }
                let delegate = PageCloseDelegate(previous: window.delegate, asks: asks)
                closing = delegate
                window.delegate = delegate
            })
            .popoutFullScreen()
            .docksAsTab(main) {
                let origin = DocumentWindowOrigins.shared.origin(of: ref)
                $0.openTab(.document(instance: ref.instance, path: ref.path), cid: origin.cid, archived: origin.archived)
            }
            .onChange(of: origin.cid, initial: true) { _, cid in docs.cid = cid }
    }
}

extension PageGuard {
    var review: QuitReview.Page { review(in: nil) }

    func review(in window: NSWindow?) -> QuitReview.Page {
        let sheet = writing().flatMap { says in
            window.flatMap { over in over.attachedSheet.map { QuitReview.Sheet(over: over, panel: $0, says: says) } }
        }
        return QuitReview.Page(name: name, turn: turn, sheet: sheet, settle: { [self] in await settle?() }, reopen: { [self] in reopen?() })
    }

    /// The one question before what cannot be saved is lost; Return keeps it. On `window` as a sheet: meanwhile the rest of
    /// the app goes on, also a quit.
    static func goesAnyway(_ title: String, stay: String = String(localized: "Cancel"), go: String, losing: [String],
                           on window: NSWindow? = nil) async -> Bool {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = losing.joined(separator: "\n")
        alert.addButton(withTitle: stay)
        alert.addButton(withTitle: go).hasDestructiveAction = true
        if let window, window.attachedSheet == nil {
            return await alert.beginSheetModal(for: window) == .alertSecondButtonReturn
        }
        NSApp.activate()
        return alert.runModal() == .alertSecondButtonReturn
    }
}

/// Asks the page before its window closes, and leaves the rest to SwiftUI's own delegate.
@MainActor
final class PageCloseDelegate: NSObject, NSWindowDelegate {
    // AppKit runs window delegate dispatch on the main thread, including Objective-C forwarding.
    nonisolated(unsafe) private weak var previous: (any NSWindowDelegate)?
    private let asks: PageGuard
    /// The main window, whose tabs a quit asks on their own.
    private let tabs: Bool

    init(previous: (any NSWindowDelegate)?, asks: PageGuard, tabs: Bool = false) {
        self.previous = previous
        self.asks = asks
        self.tabs = tabs
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard previous?.windowShouldClose?(sender) != false else { return false }
        guard asks.holds() else { return true }
        asks.ask { [weak sender] in sender?.close() }
        return false
    }

    /// The main window.
    static var main: NSWindow? {
        NSApp.windows.first { ($0.delegate as? PageCloseDelegate)?.tabs == true }
    }

    /// The document windows that hold something.
    static var holding: [(page: PageGuard, window: NSWindow)] {
        NSApp.windows.compactMap { window in
            guard let page = window.delegate as? PageCloseDelegate, !page.tabs, page.asks.holds() else { return nil }
            return (page.asks, window)
        }
    }

    override nonisolated func responds(to selector: Selector!) -> Bool {
        super.responds(to: selector) || previous?.responds(to: selector) == true
    }

    override nonisolated func forwardingTarget(for selector: Selector!) -> Any? {
        if let previous, previous.responds(to: selector) { return previous }
        return super.forwardingTarget(for: selector)
    }
}

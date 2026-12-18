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
            reply: { main.replyFromDocument($0, path: ref.path, instance: ref.instance, store: store) },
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
            .documentSaver(saver)
            .popoutFullScreen()
            .docksAsTab(main) {
                let origin = DocumentWindowOrigins.shared.origin(of: ref)
                $0.openTab(.document(instance: ref.instance, path: ref.path), cid: origin.cid, archived: origin.archived)
            }
            .onChange(of: origin.cid, initial: true) { _, cid in docs.cid = cid }
    }
}

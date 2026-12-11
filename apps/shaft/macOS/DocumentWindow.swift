import SHAFTKit
import SwiftUI

/// The instance and path identify the window. The chat is the context of its first opening.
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

struct DocumentWindow: View {
    let ref: DocumentWindowRef
    let store: InstancesStore
    let main: MacState
    @State private var docs: DocumentsStore
    @State private var saver = DocumentSaver()
    @State private var openedArchived: Bool
    @Environment(\.openWindow) private var openWindow
    @Environment(\.dismissWindow) private var dismissWindow

    init(store: InstancesStore, ref: DocumentWindowRef, main: MacState) {
        self.ref = ref
        self.store = store
        self.main = main
        _docs = State(initialValue: DocumentsStore(client: store.client, instance: ref.instance, cid: ref.cid))
        _openedArchived = State(initialValue: ref.archived)
    }

    var body: some View {
        let archived = openedArchived || store.resolve(ref.instance, ChatRef(cid: docs.cid)).isEarlier
        DocumentDetailView(path: ref.path, actions: DocumentActions(
            archived: archived,
            hasQuotes: {
                guard let screen = main.currentScreen, screen.instance == ref.instance else { return false }
                return !screen.chat.draft.quotes.isEmpty
            },
            reply: { main.replyFromDocument($0, path: ref.path, instance: ref.instance, store: store) },
            openDocument: { path in
                openWindow(id: DocumentWindowRef.windowID,
                           value: DocumentWindowRef(instance: ref.instance, path: path,
                                                    cid: docs.cid, archived: archived))
            }), popout: true, onDelete: {
                dismissWindow(id: DocumentWindowRef.windowID, value: ref)
            })
            .environment(docs)
            .environment(saver)
            .documentSaver(saver)
            .navigationTitle("\((ref.path as NSString).lastPathComponent) · \(ref.instance)")
            .popoutFullScreen()
    }
}

import SHAFTKit
import SwiftUI

/// An earlier chat pushed over the current one (§5).
struct ArchivedRoute: Hashable {
    let instance: String
    let cid: String

    /// `chosen` is this very thread, open again: its read-only page gives way to it.
    func shows(_ chosen: ChatSelection) -> Bool {
        chosen.instance == instance && chosen.ref == .thread(cid)
    }
}

/// An earlier chat, read-only, holding its own store while it is on screen.
struct ArchivedChatView: View {
    let route: ArchivedRoute
    let openThread: (ChatRef) -> Void
    var back: () -> Void
    @Environment(InstancesStore.self) private var store
    @State private var chat: ChatStore?

    var body: some View {
        Group {
            if let chat {
                ChatScreen(chat: chat, backToCurrent: back, openThread: openThread)
            } else {
                ProgressView()
            }
        }
        .onAppear {
            if chat == nil { chat = store.archivedChat(route.instance, cid: route.cid) }
        }
    }
}

import AppKit
import SwiftUI

/// The pop out windows a Command-click opens: the same as the inspector's Open in New Window.
@MainActor
enum LinkWindows {
    static func open(_ target: String, instance: String, cid: String?, archived: Bool, using openWindow: OpenWindowAction) {
        switch LinkClick.target(target) {
        case .document(let path):
            let ref = DocumentWindowRef(instance: instance, path: path, cid: cid, archived: archived)
            DocumentWindowOrigins.shared.note(ref)
            openWindow(id: DocumentWindowRef.windowID, value: ref)
        case .artifact(let slug):
            let ref = ArtifactWindowRef(instance: instance, slug: slug, readOnly: archived ? true : nil)
            openWindow(id: ArtifactWindowRef.windowID, value: ref)
        }
    }
}

extension ChatScreenModel {
    func popOut(_ target: String, using openWindow: OpenWindowAction) {
        LinkWindows.open(target, instance: instance, cid: chat.ref.cid, archived: archived, using: openWindow)
    }

    func openClickedTarget(_ target: String, thread: String? = nil, using openWindow: OpenWindowAction,
                           flags: NSEvent.ModifierFlags? = nil) {
        // The click's own event (a SwiftUI button's action runs inside it), else the keys held now.
        if LinkClick.popsOut(flags ?? NSApp.currentEvent?.modifierFlags ?? NSEvent.modifierFlags) {
            popOut(target, using: openWindow)
        } else {
            openDocument(target, thread: thread)
        }
    }
}

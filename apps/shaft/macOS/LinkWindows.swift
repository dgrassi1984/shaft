import AppKit
import SHAFTKit
import SwiftUI

/// Where a document or an artifact opens: a tab of the main window, a tab behind the one shown, or a window of its own
/// (the same as a tab's Open in New Window).
@MainActor
enum LinkWindows {
    /// The main window's state, which holds its tabs: set once by the app delegate.
    static weak var main: MacState?

    static func open(_ target: String, instance: String, cid: String?, archived: Bool, using openWindow: OpenWindowAction) {
        switch TabPageContent.target(target, instance: instance) {
        case .document(let instance, let path):
            let ref = DocumentWindowRef(instance: instance, path: path, cid: cid, archived: archived)
            DocumentWindowOrigins.shared.note(ref)
            openWindow(id: DocumentWindowRef.windowID, value: ref)
        case .artifact(let instance, let slug):
            let ref = ArtifactWindowRef(instance: instance, slug: slug, readOnly: archived ? true : nil)
            openWindow(id: ArtifactWindowRef.windowID, value: ref)
        case .meeting, .chat, .place:
            break
        }
    }

    /// Follow a click on `target`. `fromChat`: while the chat shares the window with a page, what it links takes that
    /// page's place, so the chat stays on screen.
    static func follow(_ target: String, instance: String, cid: String?, archived: Bool, thread: String? = nil,
                       click: LinkClick, fromChat: Bool = false, using openWindow: OpenWindowAction) {
        if click == .window {
            open(target, instance: instance, cid: cid, archived: archived, using: openWindow)
        } else {
            main?.openTab(.target(target, instance: instance), cid: cid, archived: archived, thread: thread,
                          background: click == .background, fromChat: fromChat)
        }
    }

    /// The keys held at the click: its own event (a SwiftUI button's action runs inside it), else those held now.
    static var click: LinkClick {
        #if DEBUG
        if let scripted { return scripted }
        #endif
        return .of(NSApp.currentEvent?.modifierFlags ?? NSEvent.modifierFlags)
    }
    #if DEBUG
    /// The keys a dev run's script holds.
    static var scripted: LinkClick?
    #endif
}

extension ChatScreenModel {
    func openClickedTarget(_ target: String, thread: String? = nil, using openWindow: OpenWindowAction,
                           flags: NSEvent.ModifierFlags? = nil) {
        LinkWindows.follow(target, instance: instance, cid: chat.ref.cid, archived: archived, thread: thread,
                           click: flags.map(LinkClick.of) ?? LinkWindows.click, fromChat: true, using: openWindow)
    }
}

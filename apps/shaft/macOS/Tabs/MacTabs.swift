import AppKit
import SHAFTKit
import SwiftUI

/// A tab being dragged: where the pointer is in the window, and what letting it go there does.
struct TabDrag: Equatable {
    let id: String
    var point: CGPoint
    var drop: TabDrop
}

/// What the main window's tabs need beside their model (SHAFTKit's `WorkspaceTabs`): the drag under way, what each page
/// asks before it goes, and where the strip and the pages are.
@MainActor
@Observable
final class TabWorkspace {
    let model: WorkspaceTabs
    var drag: TabDrag?
    /// A pop out window held over the strip: let go there, it becomes a tab.
    var docking = false
    /// ⌘T's picker is open.
    var picking = false
    /// The comment thread a tab was opened for, until its page has shown it.
    var threads: [String: String] = [:]
    /// What was opened, the latest first: the picker's order before anything is typed.
    private(set) var recent: [String] = UserDefaults.standard.stringArray(forKey: "workspace.recent") ?? []
    /// The server the tabs are of.
    private(set) var server = UserDefaults.standard.url(forKey: "workspace.server")
    /// The pages' area and the strip, in the window's coordinates.
    @ObservationIgnored var area: CGRect = .zero
    @ObservationIgnored var strip: CGRect = .zero
    /// The room the strip gives the tabs, and where their row starts (it scrolls): a drag is told in the window's
    /// coordinates.
    var room: CGFloat = 600
    /// The left edge of the scroll view stays put while the row scrolls.
    @ObservationIgnored var visibleOrigin: CGFloat = 0
    @ObservationIgnored var origin: CGFloat = 0
    @ObservationIgnored fileprivate var middlePressed: String?
    @ObservationIgnored private var guards: [String: PageGuard] = [:]
    /// Where a tab dragged out of the window was let go: its window opens there.
    @ObservationIgnored var popOutPoint: NSPoint?

    init(defaults: UserDefaults = .standard) { model = WorkspaceTabs(defaults: defaults) }

    var layout: TabStripLayout {
        let pinned = model.tabs.filter(\.pinned).count
        return TabStripLayout(room: room, pinned: pinned, others: model.tabs.count - pinned)
    }

    /// Only the visible part of the scrolling row can be clicked.
    func tab(at point: CGPoint) -> WorkspaceTab? {
        guard point.y >= strip.minY, point.y < strip.maxY,
              point.x >= visibleOrigin, point.x < visibleOrigin + room,
              let index = layout.tab(at: point.x - origin) else { return nil }
        return model.tabs[index]
    }

    /// The chat and a page are side by side on screen now.
    var splitShown: Bool { model.homeVisible && model.beside != nil }

    /// The tab that Close Tab and the other tab commands act on: the one chosen, else the page beside the chat.
    var target: WorkspaceTab? {
        model.current ?? (splitShown ? model.tabs.first { $0.id == model.beside } : nil)
    }

    /// Paired with another server: the tabs of the one before name nothing there.
    func adopt(_ url: URL) {
        guard server != url else { return }
        if server != nil {
            model.removeAll()
            guards = [:]
            threads = [:]
            recent = []
            UserDefaults.standard.removeObject(forKey: "workspace.recent")
        }
        server = url
        UserDefaults.standard.set(url, forKey: "workspace.server")
    }

    /// Asks each page that holds something, one after the other, showing it; `done` once all let go.
    func leaveAll(asked: Set<String> = [], _ done: @escaping () -> Void) {
        guard let next = model.tabs.first(where: { !asked.contains($0.id) && guards[$0.id]?.holds() == true }) else {
            letGo = true
            done()
            letGo = false
            return
        }
        model.select(next.id)
        pageGuard(next.id).ask { [self] in leaveAll(asked: asked.union([next.id]), done) }
    }

    /// Every page that holds something has said it may go: set while `leaveAll` finishes.
    @ObservationIgnored private var letGo = false
    var holds: Bool { !letGo && guards.values.contains { $0.holds() } }

    func pageGuard(_ id: String) -> PageGuard {
        if let known = guards[id] { return known }
        let made = PageGuard()
        guards[id] = made
        return made
    }

    func close(_ id: String) {
        pageGuard(id).ask { [self] in
            model.close(id)
            guards[id] = nil
            threads[id] = nil
        }
    }

    /// Each in turn, as one may hold its place with a question.
    func closeOthers(keeping id: String) {
        for tab in model.tabs where tab.id != id && !tab.pinned { close(tab.id) }
    }

    func note(_ id: String) {
        recent = Array(([id] + recent.filter { $0 != id }).prefix(40))
        UserDefaults.standard.set(recent, forKey: "workspace.recent")
    }
}

extension MacState {
    /// What the sidebar draws as chosen: the page of the tab shown alone, else what the chat's tab holds.
    var sidebarPlace: SidebarPlace {
        guard !tabs.model.homeVisible, let tab = tabs.model.current else { return place }
        return tab.content.pin.map { .page($0) } ?? .meetings
    }

    func openTab(_ content: TabPageContent, title: String? = nil, cid: String? = nil, archived: Bool = false,
                 thread: String? = nil, background: Bool = false, fromChat: Bool = false) {
        let besides = fromChat && !background && tabs.splitShown
        let id = tabs.model.open(content, title: title ?? knownTitle(content), cid: cid, archived: archived,
                                 background: background || besides)
        if besides { tabs.model.split(id, side: tabs.model.besideSide) }
        if let thread { tabs.threads[id] = thread }
        tabs.note(id)
    }

    /// Opened from an earlier conversation, or from one that has ended since.
    func readOnly(_ tab: WorkspaceTab) -> Bool {
        tab.archived || tab.content.instance.map { store?.resolve($0, ChatRef(cid: tab.cid)).isEarlier == true } == true
    }

    /// An artifact's title as a sidebar pin names it, before its page has loaded.
    private func knownTitle(_ content: TabPageContent) -> String? {
        store?.pins.first { $0.id == content.id }?.title
    }

    /// The tab in a window of its own, at `point` when it was dragged there.
    func popOut(_ id: String, at point: NSPoint? = nil) {
        guard let tab = tabs.model.tabs.first(where: { $0.id == id }), let openWindow else { return }
        tabs.pageGuard(id).ask { [self] in
            tabs.popOutPoint = point
            let readOnly = readOnly(tab)
            switch tab.content {
            case .document(let instance, let path):
                let ref = DocumentWindowRef(instance: instance, path: path, cid: tab.cid, archived: readOnly)
                DocumentWindowOrigins.shared.note(ref)
                openWindow(id: DocumentWindowRef.windowID, value: ref)
            case .artifact(let instance, let slug):
                openWindow(id: ArtifactWindowRef.windowID,
                           value: ArtifactWindowRef(instance: instance, slug: slug, readOnly: readOnly ? true : nil))
            case .meeting(let meeting):
                openWindow(id: MeetingPage.windowID, value: meeting)
            }
            tabs.model.close(id)
        }
    }

    /// The keys a browser has for its tabs, taken before the menus and the text view in use see them: ⌘W closes the
    /// tab rather than the window, ⌃Tab is a text view's own key, and ⇧⌘T found the menu's ⌘T.
    func takesTabKey(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection([.command, .control, .option, .shift])
        if tabs.picking {
            // The picker is in front: ⌘W closes it, and the tabs under it stay as they are.
            guard flags == .command, event.charactersIgnoringModifiers == "w" else { return false }
            tabs.picking = false
            return true
        }
        if event.keyCode == 48, flags == .control || flags == [.control, .shift] {
            guard !tabs.model.tabs.isEmpty else { return false }
            tabs.model.step(flags.contains(.shift) ? -1 : 1)
            return true
        }
        guard let key = event.charactersIgnoringModifiers?.lowercased() else { return false }
        if key == "t", flags == [.command, .shift], tabs.model.canReopen {
            tabs.model.reopen()
            return true
        }
        guard flags == .command else { return false }
        if key == "w", let tab = tabs.target {
            tabs.close(tab.id)
            return true
        }
        if let position = Int(key), (1...9).contains(position), !tabs.model.tabs.isEmpty {
            tabs.model.select(position: position)
            return true
        }
        return false
    }

    /// Middle clicks close the tab pressed only if the mouse is let go over it again.
    func takesTabMouse(_ event: NSEvent, in target: NSWindow? = nil) -> Bool {
        guard event.type == .otherMouseDown || event.type == .otherMouseUp,
              event.buttonNumber == 2 else { return false }
        let pressed = tabs.middlePressed
        tabs.middlePressed = nil
        guard let window = event.window ?? target, MacRoot.isMain(window), window.attachedSheet == nil,
              !tabs.picking else { return false }
        // The driver's CGEvent has screen coordinates and no window of its own.
        let location = event.window == nil ? window.convertPoint(fromScreen: event.locationInWindow)
                                           : event.locationInWindow
        let height = window.contentView?.superview?.bounds.height ?? window.frame.height
        let tab = tabs.tab(at: CGPoint(x: location.x, y: height - location.y))
        if event.type == .otherMouseDown {
            tabs.middlePressed = tab?.id
            return tab != nil
        }
        guard let pressed else { return false }
        if let tab, tab.id == pressed { tabs.close(tab.id) }
        return true
    }

    /// The dots and the titles of the tabs: what changed on the server in the pages not on screen.
    func followTabs() async {
        guard let client = store?.client else { return }
        let contents = tabs.model.tabs.map(\.content)
        for instance in Set(contents.compactMap(\.instance)) {
            var marks: [String: String] = [:]
            let mine = contents.filter { $0.instance == instance }
            if mine.contains(where: { if case .document = $0 { true } else { false } }),
               let list = try? await client.docs(instance) {
                for doc in list.docs {
                    marks[TabPageContent.document(instance: instance, path: doc.path).id] = "\(doc.sha)|\(doc.commentsRev ?? String(doc.openComments))"
                }
            }
            if mine.contains(where: { if case .artifact = $0 { true } else { false } }),
               let list = try? await client.artifacts(instance) {
                for entry in list.artifacts {
                    let id = TabPageContent.artifact(instance: instance, slug: entry.slug).id
                    marks[id] = "\(entry.version)|\(entry.commentsRev)"
                    tabs.model.setTitle(id, entry.title)
                }
            }
            guard !Task.isCancelled else { return }
            tabs.model.noteListed(marks)
        }
    }
}

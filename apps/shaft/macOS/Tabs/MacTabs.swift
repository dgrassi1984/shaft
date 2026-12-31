import AppKit
import os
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
    /// The tab under the pointer: the strip says its title.
    var hovered: String?
    /// The tab whose icon is being chosen.
    var iconFor: String?
    /// The comment thread a tab was opened for, until its page has shown it.
    var threads: [String: String] = [:]
    /// What was opened, the latest first: the picker's order before anything is typed.
    private(set) var recent: [String] = UserDefaults.standard.stringArray(forKey: "workspace.recent") ?? []
    /// The server the tabs are of.
    private(set) var server = UserDefaults.standard.url(forKey: "workspace.server")
    /// The pages' area and the strip, in the window's coordinates.
    @ObservationIgnored var area: CGRect = .zero
    @ObservationIgnored var strip: CGRect = .zero
    /// The sidebar column in the window's coordinates, zero while hidden.
    @ObservationIgnored var sidebar: CGRect = .zero
    /// The strip `strip` was measured on.
    @ObservationIgnored var stripShown: UUID?
    /// Each tab's own place in the window, for the mouse.
    @ObservationIgnored let anchors = TabAnchors()
    /// The room the strip gives the tabs, and where their row starts (it scrolls): a drag is told in the window's
    /// coordinates.
    var room: CGFloat = 600
    /// The left edge of the scroll view stays put while the row scrolls.
    @ObservationIgnored var visibleOrigin: CGFloat = 0
    @ObservationIgnored var origin: CGFloat = 0
    @ObservationIgnored fileprivate var middlePressed: String?
    @ObservationIgnored private var guards: [String: PageGuard] = [:]
    /// Each thread tab's own: its side panel is not the first tab's.
    @ObservationIgnored private(set) var shells: [String: ChatShell] = [:]
    /// Where a tab dragged out of the window was let go: its window opens there.
    @ObservationIgnored var popOutPoint: NSPoint?

    init(defaults: UserDefaults = .standard) {
        model = WorkspaceTabs(defaults: defaults)
        // A section this version does not have (saved by a later one) would be an empty page.
        for tab in model.tabs { if case .place = tab.content, tab.content.place == nil { model.close(tab.id) } }
    }

    var layout: TabStripLayout {
        let pinned = model.tabs.prefix(while: \.pinned).count
        let naturals = model.tabs.dropFirst(pinned).map { TabMetrics.naturalWidth($0.title) }
        return TabStripLayout(room: room, pinned: pinned, naturals: naturals)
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
            shells = [:]
            threads = [:]
            recent = []
            UserDefaults.standard.removeObject(forKey: "workspace.recent")
        }
        server = url
        UserDefaults.standard.set(url, forKey: "workspace.server")
    }

    /// The main window closes as a quit does: every page is saved at once, and one question at most says what would be
    /// lost. `done` once all let go.
    func leaveAll(_ done: @escaping () -> Void) {
        guard !leaving else { return }                          // already on its way
        leaving = true
        Task {
            let goes = await QuitReview.run({ [self] in holding.map(\.review) },
                                            late: String(localized: "The last changes are not saved yet."), attended: { true },
                                            ask: { await PageGuard.goesAnyway(String(localized: "Close and lose what is not saved?"),
                                                                              go: String(localized: "Close Anyway"), losing: $0,
                                                                              on: PageCloseDelegate.main) })
            leaving = false
            guard goes else { return }
            let held = holding
            go(done)
            held.forEach { $0.reopen?() }                       // still here: the close did not go on
        }
    }

    @ObservationIgnored private var leaving = false

    private func go(_ done: () -> Void) {
        letGo = true
        done()
        letGo = false
    }

    /// Every page that holds something has said it may go: set while `leaveAll` finishes.
    @ObservationIgnored private var letGo = false
    var holds: Bool { !letGo && guards.values.contains { $0.holds() } }
    var holding: [PageGuard] { guards.values.filter { $0.holds() } }

    func shell(_ id: String, like home: ChatShell) -> ChatShell {
        if let known = shells[id] { return known }
        let made = ChatShell()
        made.width = home.width
        made.sidebarWidth = home.sidebarWidth
        made.sharesWindow = splitShown && model.beside == id
        shells[id] = made
        return made
    }

    func pageGuard(_ id: String) -> PageGuard {
        if let known = guards[id] { return known }
        let made = PageGuard()
        guards[id] = made
        return made
    }

    func close(_ id: String) {
        pageGuard(id).ask { [self] in
            model.close(id)
            if hovered == id { hovered = nil }
            if iconFor == id { iconFor = nil }
            guards[id] = nil
            shells[id] = nil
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
        if tabs.model.current?.content.thread != nil { return .chat }
        if let chosen = tabs.model.current?.content.place { return chosen }
        guard !tabs.model.homeVisible, let tab = tabs.model.current else { return place }
        return tab.content.pin.map { .page($0) } ?? .meetings
    }

    func openTab(_ content: TabPageContent, title: String? = nil, cid: String? = nil, archived: Bool = false,
                 thread: String? = nil, background: Bool = false, fromChat: Bool = false) {
        // A link in the thread beside the chat leaves it there: what it names gets a tab of its own.
        let besides = fromChat && !background && tabs.splitShown && tabs.model.current?.content.thread == nil
        let id = tabs.model.open(content, title: title ?? knownTitle(content), cid: cid, archived: archived,
                                 background: background || besides)
        if besides { tabs.model.split(id, side: tabs.model.besideSide) }
        if let thread { tabs.threads[id] = thread }
        tabs.note(content.thread.map { "chat:\($0.instance)/\($0.ref?.cid ?? "")" } ?? id)      // the picker's name for it
    }

    /// Opened from an earlier conversation, or from one that has ended since.
    func readOnly(_ tab: WorkspaceTab) -> Bool {
        tab.archived || tab.content.instance.map { store?.resolve($0, ChatRef(cid: tab.cid)).isEarlier == true } == true
    }

    func canPinToSidebar(_ tab: WorkspaceTab) -> Bool {
        guard let store, !readOnly(tab) else { return false }
        return switch tab.content {
        case .document: store.docPinsSupported
        case .artifact: store.pinsSupported
        case .chat(_, let cid): cid != ChatRef.fromID && threadRow(tab.content) != nil
        case .meeting, .place: false
        }
    }

    func pinnedInSidebar(_ tab: WorkspaceTab) -> Bool {
        switch tab.content {
        case .document, .artifact: store?.pins.contains { $0.id == tab.content.pin?.id } == true
        case .chat: threadRow(tab.content)?.isPinned == true
        case .meeting, .place: false
        }
    }

    func pinToSidebar(_ tab: WorkspaceTab, _ pinned: Bool = true) {
        guard let store, canPinToSidebar(tab), pinnedInSidebar(tab) != pinned else { return }
        Task {
            switch tab.content {
            case .document(let instance, let path):
                await store.setDocPin(instance, path: path, pinned: pinned)
            case .artifact(let instance, let slug):
                await store.setPin(SidebarPin(instance: instance, slug: slug, title: tab.title, version: ""), pinned: pinned)
            case .chat(let instance, let cid):
                await store.setThreadPin(instance, id: cid, pinned: pinned)
            case .meeting, .place: break
            }
        }
    }

    /// A page's title as a sidebar pin names it, before its page has loaded.
    private func knownTitle(_ content: TabPageContent) -> String? {
        if let title = threadRow(content)?.title ?? store?.pins.first(where: { $0.id == content.id })?.title {
            return title
        }
        if case .document(let instance, let path) = content {
            return store?.knownDocumentTitle(instance, path: path)
        }
        return nil
    }

    private func threadRow(_ content: TabPageContent) -> ThreadRow? {
        guard case .chat(let instance, let cid) = content else { return nil }
        return store?.threads(instance)?.threads.first { $0.id == cid }
    }

    /// The dot: a page changed since it was last on screen, a thread with a reply not read.
    func changed(_ tab: WorkspaceTab) -> Bool {
        if tab.content.thread != nil { return threadRow(tab.content)?.unread == true && !tabs.model.visible.contains(tab.id) }
        return tabs.model.changed.contains(tab.id)
    }

    /// What the sidebar and the Chat menu act on: the thread of the tab in use, else the first tab's chat.
    var shownSelection: ChatSelection? { tabs.model.current?.content.thread ?? selection }

    /// The shell of the chat in use.
    var activeShell: ChatShell {
        guard let tab = tabs.model.current, tab.content.thread != nil else { return shell }
        return tabs.shell(tab.id, like: shell)
    }

    /// A thread in a tab of its own; anything else only shows in the first tab.
    func openInTab(_ chosen: ChatSelection, background: Bool = false) {
        guard let content = TabPageContent(chosen) else { return open(chosen) }
        vacate(content) { [self] in openTab(content, background: background) }
    }

    func reopenTab() {
        guard let content = tabs.model.reopens else { return }
        if let section = content.place, section == place { place = .chat }
        // Another tab closed meanwhile is not the one asked for.
        vacate(content) { [self] in if tabs.model.reopens == content { tabs.model.reopen() } }
    }

    /// One screen per conversation: two would both follow it, and the one that goes would stop the other. The first tab
    /// moves to the instance's Main before the thread it shows gets a tab, with time for its screen to have gone.
    private func vacate(_ content: TabPageContent, then open: @escaping @MainActor () -> Void) {
        guard let thread = content.thread, let store, store.resolve(thread) == selection.map(store.resolve),
              thread.instance == selection?.instance else { return open() }
        selection = ChatSelection(thread.instance, store.defaultRef(thread.instance))
        Task {
            try? await Task.sleep(for: .milliseconds(60))
            vacate(content, then: open)                      // gone back to meanwhile, by a notification say
        }
    }

    /// Threads renamed, or ended: the tab in use stays to be read until it is left, as the first tab's chat does.
    func followThreadTabs() {
        guard let store else { return }
        for tab in tabs.model.tabs {
            guard let thread = tab.content.thread else { continue }
            if let row = threadRow(tab.content) { tabs.model.setTitle(tab.id, row.title) }
            let now = store.resolve(thread)
            // `.current`: the server has no threads (any more), and every one of these would show its one chat.
            if now == .current || (now.isEarlier && tabs.model.selected != tab.id) { tabs.close(tab.id) }
        }
    }

    /// A click in the split view says which side the menus, the sidebar and ⌘ keys are for.
    func notePaneClick(_ event: NSEvent) {
        guard tabs.splitShown, let beside = tabs.model.beside, let window = event.window, MacRoot.isMain(window),
              window.attachedSheet == nil, !tabs.picking else { return }
        let height = window.contentView?.superview?.bounds.height ?? window.frame.height
        let point = CGPoint(x: event.locationInWindow.x, y: height - event.locationInWindow.y)
        guard tabs.area.contains(point) else { return }
        let side = onPage(point.x) ? beside : nil
        if tabs.model.selected != side { tabs.model.select(side) }
    }

    private func onPage(_ x: CGFloat) -> Bool {
        SplitLayout.onPage(x - tabs.area.minX, fraction: tabs.model.besideFraction,
                           leading: tabs.model.besideSide == .leading, in: tabs.area.width)
    }

    /// The keyboard goes with the side in use: typed into one chat while Send and the menus are for the other, a message
    /// reached the wrong one. A click has already put it where it landed; left on the other side, it comes over.
    func settlePaneFocus() {
        DispatchQueue.main.async { [self] in
            guard tabs.splitShown, let window = NSApp.windows.first(where: MacRoot.isMain),
                  let view = window.firstResponder as? NSView, view !== window.contentView else { return }
            let x = view.convert(NSPoint(x: view.bounds.midX, y: view.bounds.midY), to: nil).x
            guard x >= tabs.area.minX, onPage(x) != (tabs.model.selected != nil) else { return }
            window.makeFirstResponder(nil)
            focusComposer()
        }
    }

    /// The tab in a window of its own, at `point` when it was dragged there.
    func popOut(_ id: String, at point: NSPoint? = nil) {
        guard let tab = tabs.model.tabs.first(where: { $0.id == id }), let openWindow,
              tab.content.hasWindow else { return }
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
            case .place:
                openMeetingsWindow()
            case .chat:
                return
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
            UXLog.shared.record(.control, "shortcut", ["action": .word("tab_picker_close"), "via": .word("key")])
            tabs.picking = false
            return true
        }
        if event.keyCode == 48, flags == .control || flags == [.control, .shift] {
            guard !tabs.model.tabs.isEmpty else { return false }
            UXLog.shared.record(.control, "shortcut", ["action": .word("tab_step"), "via": .word("key")])
            tabs.model.step(flags.contains(.shift) ? -1 : 1)
            return true
        }
        guard let key = event.charactersIgnoringModifiers?.lowercased() else { return false }
        if key == "t", flags == [.command, .shift], tabs.model.canReopen {
            UXLog.shared.record(.control, "shortcut", ["action": .word("tab_reopen"), "via": .word("key")])
            reopenTab()
            return true
        }
        guard flags == .command else { return false }
        if key == "w", let tab = tabs.target {
            UXLog.shared.record(.control, "shortcut", ["action": .word("tab_close"), "via": .word("key")])
            tabs.close(tab.id)
            return true
        }
        if let position = Int(key), (1...9).contains(position), !tabs.model.tabs.isEmpty {
            UXLog.shared.record(.control, "shortcut", ["action": .word("tab_select"), "via": .word("key")])
            tabs.model.select(position: position)
            return true
        }
        return false
    }

    private static let mouseLog = Logger(subsystem: "SHAFT", category: "Tabs")

    /// Middle clicks close the tab pressed only if the mouse is let go over it again.
    func takesTabMouse(_ event: NSEvent) -> Bool {
        guard event.type == .otherMouseDown || event.type == .otherMouseUp else { return false }
        let window = event.window
        let tab = window.flatMap { tabs.anchors.tab(at: event.locationInWindow, in: $0) }
        // In the Mac's log, to tell why a press closed nothing: no title, only the button and whether it was on a tab.
        let place = window.map { MacRoot.isMain($0) ? "main" : "other" } ?? "none"
        let said = "\(event.type == .otherMouseDown ? "down" : "up") button \(event.buttonNumber) "
            + "clicks \(event.clickCount) window \(place) tab \(tab != nil)"
        Self.mouseLog.notice("\(said, privacy: .public)")
        guard event.buttonNumber == 2 else { return false }
        let pressed = tabs.middlePressed
        tabs.middlePressed = nil
        guard let window, MacRoot.isMain(window), window.attachedSheet == nil, !tabs.picking,
              tabs.drag == nil else { return false }
        if event.type == .otherMouseDown {
            tabs.middlePressed = tab
            return tab != nil
        }
        guard let pressed else { return false }
        if tab == pressed {
            UXControlLog.used("tab_close", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
            tabs.close(pressed)
        }
        return true
    }

    /// The dots and the titles of the tabs: what changed on the server in the pages not on screen.
    func followTabs() async {
        guard let client = store?.client else { return }
        let contents = tabs.model.tabs.map(\.content)
        for instance in Set(contents.compactMap(\.instance)) {
            var marks: [String: String] = [:]
            let mine = contents.filter { $0.instance == instance }
            if mine.contains(where: { if case .document = $0 { true } else { false } }) {
                let docs = DocumentsStore(client: client, instance: instance)
                store?.trackDocumentTitles(in: docs)
                let current = await docs.refreshList()
                for doc in current ? docs.list?.docs ?? [] : [] {
                    let id = TabPageContent.document(instance: instance, path: doc.path).id
                    marks[id] = "\(doc.sha)|\(doc.commentsRev ?? String(doc.openComments))"
                    tabs.model.setTitle(id, doc.title)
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

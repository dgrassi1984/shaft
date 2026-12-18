import AppKit
import SHAFTKit
import SwiftUI

/// What the strip's tabs show: the chat's own pane, a tab's page alone, or the two side by side. A page keeps its place
/// (what is scrolled, typed, open) while another tab shows, so the last few stay in memory, drawn behind with no
/// toolbar and no polling.
struct TabArea<Home: View, Section: View>: View {
    let state: MacState
    let store: InstancesStore
    let model: AppModel
    /// What the first tab is called.
    let homeTitle: String
    /// A section of the sidebar in a tab.
    @ViewBuilder let section: (SidebarPlace) -> Section
    @ViewBuilder let home: () -> Home
    @Environment(\.scenePhase) private var scenePhase
    /// The pages kept, the latest shown last.
    @State private var kept: [String] = []
    @State private var resizing: Double?


    private var tabs: WorkspaceTabs { state.tabs.model }

    /// The chat waits behind a tab as the pages do. What else its tab can hold (Meetings, Reminders, an earlier chat)
    /// has toolbars of its own that nothing hides, and is built again as it was before tabs.
    private var homeKept: Bool {
        tabs.homeVisible || (state.place == .chat && state.path.isEmpty)
    }

    var body: some View {
        GeometryReader { geometry in
            let size = geometry.size
            let split = state.tabs.splitShown
            let page = split ? SplitLayout.pageWidth(resizing ?? tabs.besideFraction, in: size.width) : size.width
            let chat = split ? size.width - page - 1 : size.width
            let leading = split && tabs.besideSide == .leading
            ZStack(alignment: .topLeading) {
                if homeKept {
                    home().environment(\.windowTitle, title).modifier(Pane(shown: tabs.homeVisible, chrome: tabs.homeVisible ? .window : .hidden,
                                         size: CGSize(width: max(0, chat), height: size.height),
                                         x: leading ? page + 1 : 0, scenePhase: scenePhase))
                }
                ForEach(pages) { tab in
                    let shown = tabs.visible.contains(tab.id)
                    self.page(tab)
                        .environment(\.pageGuard, state.tabs.pageGuard(tab.id))
                        .environment(\.windowTitle, title ?? homeTitle)      // never names the window behind the chat
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(Color.canvas)
                        .modifier(Pane(shown: shown, chrome: !shown ? .hidden : split ? .bar : .window,
                                       size: CGSize(width: max(0, page), height: size.height),
                                       x: split && !leading ? chat + 1 : 0, scenePhase: scenePhase, clips: true))
                }
                if split { divider(at: leading ? page : chat, size: size, leading: leading) }
                if let drop = state.tabs.drag?.drop, drop == .leading || drop == .trailing {
                    RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                        .fill(Color.brand.opacity(0.14))
                        .strokeBorder(Color.brand, lineWidth: 2)
                        .padding(Design.Space.s8)
                        .frame(width: size.width / 2, height: size.height)
                        .offset(x: drop == .trailing ? size.width / 2 : 0)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
        }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { state.tabs.area = $0 }
        .onChange(of: tabs.visible, initial: true) { old, new in
            // Left as it was on screen: the next listing is what later changes are told from.
            for id in old where !new.contains(id) { tabs.noteSeen(id, mark: nil) }
            kept = KeptPages.after(new, in: kept) { state.tabs.pageGuard($0).holds() }
        }
        .onChange(of: tabs.tabs.map(\.id)) { _, ids in kept.removeAll { !ids.contains($0) } }
    }

    /// The window's title while a tab shows alone; nil: what the first tab shows says it.
    private var title: String? {
        tabs.homeVisible ? nil : tabs.current.map { tab in
            tab.content.instance.map { "\(tab.title) · \($0)" } ?? tab.title
        }
    }

    @ViewBuilder
    private func page(_ tab: WorkspaceTab) -> some View {
        if let place = tab.content.place { section(place) }
        else { TabPage(state: state, store: store, model: model, tab: tab) }
    }

    private var pages: [WorkspaceTab] {
        // In the strip's order whatever was shown last: a page moved in the list would be built again.
        let visible = tabs.visible
        guard state.tabs.server == store.client.credential.baseURL else { return [] }      // not yet this server's
        return tabs.tabs.filter { tab in
            if visible.contains(tab.id) { return true }
            return kept.contains(tab.id)
        }.sorted { $0.id < $1.id }
    }

    private func divider(at x: CGFloat, size: CGSize, leading: Bool) -> some View {
        Rectangle().fill(Color.hairline).frame(width: 1, height: size.height)
            .overlay {
                Color.clear.frame(width: 9).contentShape(Rectangle())
                    .pointerStyle(.columnResize)
                    .gesture(DragGesture(minimumDistance: 1, coordinateSpace: .global)
                        .onChanged { value in
                            let at = (value.location.x - state.tabs.area.minX) / max(1, size.width)
                            resizing = min(0.75, max(0.25, leading ? at : 1 - at))
                        }
                        .onEnded { _ in
                            if let resizing { tabs.resizeSplit(resizing) }
                            resizing = nil
                        })
                    .onTapGesture(count: 2) { tabs.resizeSplit(0.5) }
            }
            .offset(x: x)
            .accessibilityLabel("Split view divider")
            .accessibilityValue("\(Int((tabs.besideFraction * 100).rounded())) percent")
            .accessibilityAdjustableAction { direction in
                tabs.resizeSplit(tabs.besideFraction + (direction == .increment ? 0.05 : -0.05))
            }
    }
}

/// One of the pages that share the window: its place, and what it may do there. One not shown stays in memory out of
/// sight, reach and VoiceOver.
private struct Pane: ViewModifier {
    let shown: Bool
    let chrome: PageChrome
    let size: CGSize
    let x: CGFloat
    let scenePhase: ScenePhase
    /// The chat's pane is not: it draws under the toolbar.
    var clips = false

    private struct Clip: ViewModifier {
        let on: Bool
        func body(content: Content) -> some View { if on { content.clipped() } else { content } }
    }

    func body(content: Content) -> some View {
        content
            .environment(\.pageChrome, chrome)
            .environment(\.scenePhase, shown ? scenePhase : .background)
            .frame(width: size.width, height: size.height)
            .modifier(Clip(on: clips))
            .offset(x: x)
            .opacity(shown ? 1 : 0)
            .allowsHitTesting(shown)
            .accessibilityHidden(!shown)
    }
}

/// One tab's page.
private struct TabPage: View {
    let state: MacState
    let store: InstancesStore
    let model: AppModel
    let tab: WorkspaceTab
    @Environment(\.pageChrome) private var chrome

    var body: some View {
        switch tab.content {
        case .meeting(let id):
            MeetingPage(client: store.client, id: id) { state.tabs.model.setTitle(tab.id, $0) }
        case .chat(let instance, let cid):
            thread(ChatSelection(instance, .thread(cid)), cid: cid)
        case .place:
            EmptyView()                                      // TabArea's `section`
        case .document, .artifact:
            if let pin = tab.content.pin {
                PinnedPage(pin: pin, reply: { text, path in
                    state.replyFromDocument(text, path: path, instance: pin.instance, cid: tab.cid, store: store)
                }, open: { other in
                    // The editor keeps the first of these it was given: the tab as it is now, not as it was then.
                    let now = state.tabs.model.tabs.first { $0.id == tab.id } ?? tab
                    state.openTab(TabPageContent(other), cid: now.cid, archived: now.archived)
                }, close: { state.tabs.close(tab.id) }, cid: tab.cid,
                   archived: state.readOnly(tab),
                   thread: Binding(get: { state.tabs.threads[tab.id] }, set: { state.tabs.threads[tab.id] = $0 }),
                   titled: { state.tabs.model.setTitle(tab.id, $0) },
                   popOut: { state.popOut(tab.id) })
                    .environment(store)
            }
        }
    }

    /// The same screen as the first tab's, with its own side panel and menus (`ChatShell`).
    private func thread(_ chosen: ChatSelection, cid: String) -> some View {
        let chat = store.chat(chosen)
        return ChatScreen(chat: chat, openArchived: { earlier in
            state.place = .chat                              // earlier chats are read in the first tab
            state.path.append(ArchivedRoute(instance: chosen.instance, cid: earlier))
        }, openThread: { ref in
            let ended = store.threads(chosen.instance)?.threads.contains { $0.id == cid } == false
            state.open(ChatSelection(chosen.instance, ref))
            if ended { state.tabs.close(tab.id) }            // ended from its own menu: the screen moves on to Main
        })
            .id(ChatSelection(chosen.instance, chat.ref))
            .environment(state.tabs.shell(tab.id, like: state.shell))
            .toolbar(removing: chrome == .window ? .title : nil)
    }
}

extension TabPageContent {
    /// The thread it shows, as the sidebar names it.
    var thread: ChatSelection? {
        if case .chat(let instance, let cid) = self { return ChatSelection(instance, .thread(cid)) }
        return nil
    }

    init?(_ chosen: ChatSelection) {
        guard case .thread(let cid) = chosen.ref else { return nil }
        self = .chat(instance: chosen.instance, cid: cid)
    }

    init(_ pin: SidebarPin) {
        if let path = pin.path { self = .document(instance: pin.instance, path: path) }
        else { self = .artifact(instance: pin.instance, slug: pin.slug) }
    }
}

/// One meeting with no list beside it: a tab, or the window the tab was dragged out to.
struct MeetingPage: View {
    static let windowID = "meeting-page"
    let client: APIClient
    let id: String
    var titled: (String) -> Void = { _ in }

    var body: some View {
        MeetingsBrowser(client: client, layout: .single(id), refreshID: 0, titled: titled) { EmptyView() }
            .id(id)
    }
}

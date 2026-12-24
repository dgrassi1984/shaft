import AppKit
import CoreText
import SHAFTKit
import SwiftUI

/// What a titled tab is drawn with, the chat's own included, and so how wide its title makes it.
enum TabMetrics {
    static let iconSize: CGFloat = 16
    static let gap = Design.Space.s4
    static let padding = Design.Space.s12
    static let margin: CGFloat = 2
    static var titleFont: NSFont { .preferredFont(forTextStyle: .callout, options: [:]) }

    static func naturalWidth(_ title: String) -> CGFloat {
        let text = (title as NSString).size(withAttributes: [.font: titleFont]).width.rounded(.up)
        return text + 1 + iconSize + gap + 2 * (padding + margin)
    }
}

/// The main window's tabs, under its toolbar: the chat's first, which never closes, the pinned ones small, the others
/// sized to their titles, and + for the picker. A tab is dragged along the strip to its place, onto a side of the page to
/// show beside the chat, onto the sidebar to pin what it shows there, or out of the window to get one of its own.
struct TabStrip: View {
    let state: MacState
    let homeTitle: String
    let homeSymbol: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// The title of the tab under the pointer shows.
    @State private var titled = false
    /// This strip, not one built again in its place.
    @State private var build = UUID()
    private var hovered: String? { state.tabs.hovered }

    private var model: WorkspaceTabs { state.tabs.model }

    var body: some View {
        // The scroll view builds its content later: it takes the tabs this layout is of.
        let tabs = model.tabs
        let layout = state.tabs.layout
        let trailing = titleTrails(in: layout)
        HStack(spacing: 0) {
            HomeTab(title: homeTitle, symbol: homeSymbol, selected: model.homeVisible) { model.select(nil) }
                .padding(.leading, Design.Space.s8 - TabMetrics.margin)
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    HStack(spacing: 0) {
                        ForEach(Array(tabs.enumerated()), id: \.element.id) { index, tab in
                            item(tab, at: index, in: layout)
                        }
                    }
                    .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minX } action: { state.tabs.origin = $0 }
                    // A tab just opened is not laid out yet when it is chosen: once the row has its new width, all of it shows.
                    .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { _ in
                        if state.tabs.drag == nil, let id = model.selected { reader.scrollTo(id) }
                    }
                }
                .scrollIndicators(.never)
                .scrollBounceBehavior(.basedOnSize)
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: {
                    state.tabs.visibleOrigin = $0.minX
                    state.tabs.room = $0.width
                }
                .onChange(of: model.selected) { _, id in if let id { reader.scrollTo(id) } }
            }
            Button { state.tabs.picking = true } label: {
                Image(systemName: "plus").frame(width: 28, height: 28).quietHitArea()
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.textSecondary)
            .padding(.horizontal, Design.Space.s4)
            .help("New Tab (⌘T)")
            .accessibilityLabel("New Tab")
        }
        .frame(height: TabStripLayout.height)
        .background(state.tabs.docking ? Color.brand.opacity(0.18) : Color.canvas)
        .overlay(alignment: .bottom) { Rectangle().fill(Color.hairline).frame(height: 1) }
        .overlay(alignment: trailing ? .topTrailing : .topLeading) { title(in: layout, trailing: trailing) }
        .onHover { if !$0 { state.tabs.hovered = nil } }      // out of the window, a tab is not always told
        .task(id: hovered) {
            // At rest over one tab first; once a title shows, the next tab's follows at once, so they can be read along.
            guard hovered != nil else {
                try? await Task.sleep(for: .milliseconds(150))
                if !Task.isCancelled { titled = false }
                return
            }
            if !titled { try? await Task.sleep(for: .milliseconds(350)) }
            if !Task.isCancelled { titled = true }
        }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: {
            state.tabs.strip = $0
            state.tabs.stripShown = build
        }
        // Not when another strip has taken its place: that one measured itself before this one went.
        .onDisappear { if state.tabs.stripShown == build { state.tabs.strip = .zero } }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Tabs")
    }

    /// Past the middle of the strip the title ends where its tab does, so it never runs off the window.
    private func titleTrails(in layout: TabStripLayout) -> Bool {
        guard let index = model.tabs.firstIndex(where: { $0.id == hovered }) else { return false }
        return state.tabs.origin + layout.x(at: index) + layout.width(at: index) / 2 > state.tabs.strip.midX
    }

    private func titleOffset(_ index: Int, in layout: TabStripLayout, trailing: Bool) -> CGFloat {
        let tabs = state.tabs
        let start = tabs.origin + layout.x(at: index)
        let left = max(tabs.visibleOrigin, start)
        let right = min(tabs.visibleOrigin + tabs.room, start + layout.width(at: index))
        return trailing ? right - tabs.strip.maxX : left - tabs.strip.minX
    }

    private func hover(_ id: String, _ over: Bool) {
        if over { state.tabs.hovered = id } else if hovered == id { state.tabs.hovered = nil }
    }

    /// The whole title of the tab under the pointer: a pinned one shows only its icon, a long one is cut. Drawn by the
    /// strip: the system's tooltip was set on the tabs and the operator never saw one (2026-12-18).
    @ViewBuilder
    private func title(in layout: TabStripLayout, trailing: Bool) -> some View {
        if titled, state.tabs.drag == nil, let index = model.tabs.firstIndex(where: { $0.id == hovered }) {
            let tab = model.tabs[index]
            VStack(alignment: .leading, spacing: 2) {
                Text(tab.title).font(.callout.weight(.medium)).foregroundStyle(Color.textPrimary)
                if let source = source(of: tab) {
                    Text(source).font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            .lineLimit(2)
            .frame(maxWidth: 320, alignment: .leading)
            .fixedSize()
            .padding(.horizontal, Design.Space.s8)
            .padding(.vertical, Design.Space.s4)
            .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
            .overlay { RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous).strokeBorder(Color.hairline) }
            .shadow(color: .black.opacity(0.2), radius: 6, y: 2)
            .offset(x: titleOffset(index, in: layout, trailing: trailing), y: TabStripLayout.height + 4)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
        }
    }

    /// Whose it is, and for a document with a name of its own the file it is.
    private func source(of tab: WorkspaceTab) -> String? {
        guard let path = tab.content.pin?.path, tab.title != (path as NSString).lastPathComponent else {
            return tab.content.instance
        }
        return tab.content.instance.map { "\($0) · \(path)" }
    }

    private func item(_ tab: WorkspaceTab, at index: Int, in layout: TabStripLayout) -> some View {
        let width = layout.width(at: index)
        let drag = state.tabs.drag?.id == tab.id ? state.tabs.drag : nil
        let shown = model.visible.contains(tab.id)
        return TabItem(tab: tab, shown: shown, beside: model.beside == tab.id, changed: state.changed(tab),
                       close: { state.tabs.close(tab.id) }, over: { hover(tab.id, $0) })
            .frame(width: width, height: TabStripLayout.height)
            .background(TabAnchor(tab: tab.id, anchors: state.tabs.anchors))
            .opacity(drag.map { $0.drop == .strip ? 1 : 0.4 } ?? 1)
            .offset(x: drag.map { $0.drop == .strip ? $0.point.x - state.tabs.origin - layout.x(at: index) - width / 2 : 0 } ?? 0)
            .zIndex(drag == nil ? 0 : 1)
            .animation(reduceMotion || drag != nil ? nil : Design.Motion.spring, value: index)
            .id(tab.id)
            .onTapGesture {
                UXControlLog.used("tab", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
                if LinkWindows.click == .window { state.popOut(tab.id) } else { model.select(tab.id) }
            }
            .gesture(dragging(tab))
            .contextMenu { TabMenu(state: state, tab: tab) }
            .popover(isPresented: Binding(get: { state.tabs.iconFor == tab.id },
                                          set: { if !$0, state.tabs.iconFor == tab.id { state.tabs.iconFor = nil } }),
                     arrowEdge: .bottom) {
                TabIconPicker(current: tab.icon) { model.setIcon(tab.id, $0) }
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(state.changed(tab) ? "\(tab.title), changed" : tab.title)
            .accessibilityAddTraits(shown ? [.isButton, .isSelected] : .isButton)
            .accessibilityAction {
                UXControlLog.used("tab", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
                model.select(tab.id)
            }
            .accessibilityAction(named: "Close Tab") {
                UXControlLog.used("tab_close", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
                state.tabs.close(tab.id)
            }
            .accessibilityAction(named: "Show Beside Chat") {
                UXControlLog.used("tab_split", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
                model.split(tab.id, side: model.besideSide)
            }
            .accessibilityActions {
                if state.canPinToSidebar(tab) {
                    let pinned = state.pinnedInSidebar(tab)
                    Button(pinned ? "Unpin from Sidebar" : "Pin to Sidebar") { state.pinToSidebar(tab, !pinned) }
                }
                if tab.content.hasWindow { Button("Open in New Window") { state.popOut(tab.id) } }
            }
    }

    private func dragging(_ tab: WorkspaceTab) -> some Gesture {
        DragGesture(minimumDistance: 6, coordinateSpace: .global)
            .onChanged { value in
                let size = NSApp.windows.first(where: MacRoot.isMain)?.frame.size ?? .zero
                var drop = TabDrop.at(value.location, content: state.tabs.area, window: CGRect(origin: .zero, size: size),
                                      sidebar: state.tabs.sidebar)
                if drop == .sidebar && !state.canPinToSidebar(tab) { drop = .none }
                state.tabs.drag = TabDrag(id: tab.id, point: value.location, drop: drop)
                if drop == .strip, let index = model.tabs.firstIndex(where: { $0.id == tab.id }) {
                    let layout = state.tabs.layout
                    let place = layout.index(at: value.location.x - state.tabs.origin, dragging: index)
                    if index != place { model.move(tab.id, to: place) }
                }
            }
            .onEnded { _ in
                let drop = state.tabs.drag?.drop ?? TabDrop.none
                state.tabs.drag = nil
                switch drop {
                case .leading: model.split(tab.id, side: .leading)
                case .trailing: model.split(tab.id, side: .trailing)
                case .window: state.popOut(tab.id, at: NSEvent.mouseLocation)
                case .sidebar: state.pinToSidebar(tab)
                case .strip, .none: break
                }
            }
    }
}

/// The chat's tab: first, and with no way to close it.
private struct HomeTab: View {
    let title: String
    let symbol: String
    let selected: Bool
    let select: () -> Void

    var body: some View {
        Button(action: select) {
            HStack(spacing: TabMetrics.gap) {
                Image(systemName: symbol).font(.caption)
                    .frame(width: TabMetrics.iconSize, height: TabMetrics.iconSize)
                Text(title).font(Font(TabMetrics.titleFont as CTFont)).lineLimit(1)
            }
            .foregroundStyle(selected ? Color.textPrimary : Color.textSecondary)
            .padding(.horizontal, TabMetrics.padding)
            .frame(height: 28)
            .frame(maxWidth: 160)
            .background(selected ? Color.rowSelected : .clear,
                        in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
            .quietHitArea()
        }
        .buttonStyle(.plain)
        .fixedSize()
        .padding(.horizontal, TabMetrics.margin)
        .help("\(title) (⌘1)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

private struct TabItem: View {
    let tab: WorkspaceTab
    let shown: Bool
    let beside: Bool
    let changed: Bool
    let close: () -> Void
    /// The pointer came over it or left: the strip says its title.
    let over: (Bool) -> Void
    @State private var hovering = false

    private var symbol: String {
        if let icon = tab.icon { return icon.symbol }
        if beside { return "rectangle.split.2x1" }
        return switch tab.content {
        case .document: "doc.text"
        case .artifact: "rectangle.on.rectangle"
        case .meeting: "waveform"
        case .chat: "bubble.left"
        case .place: tab.content.place?.symbol ?? "square"
        }
    }

    var body: some View {
        HStack(spacing: TabMetrics.gap) {
            ZStack {
                if hovering && !tab.pinned {
                    Button(action: close) {
                        Image(systemName: "xmark").font(.caption2.weight(.semibold))
                            .frame(width: TabMetrics.iconSize, height: TabMetrics.iconSize).quietHitArea()
                    }
                    .buttonStyle(.plain)
                    .help("Close Tab (⌘W)")
                } else {
                    Image(systemName: symbol).font(tab.pinned ? .callout : .caption)
                        .foregroundStyle(tab.icon?.tint.map { AnyShapeStyle($0.color) } ?? AnyShapeStyle(.foreground))
                }
            }
            .frame(width: TabMetrics.iconSize, height: TabMetrics.iconSize)
            .overlay(alignment: .topTrailing) {
                if changed { Circle().fill(Color.brand).frame(width: 6, height: 6).offset(x: 3, y: -2) }
            }
            if !tab.pinned {
                // A file's end tells files apart, a thread's beginning threads.
                Text(tab.title).font(Font(TabMetrics.titleFont as CTFont)).lineLimit(1)
                    .truncationMode(tab.content.thread == nil ? .middle : .tail)
            }
        }
        .foregroundStyle(shown ? Color.textPrimary : Color.textSecondary)
        .padding(.horizontal, tab.pinned ? 0 : TabMetrics.padding)
        .frame(maxWidth: .infinity, alignment: tab.pinned ? .center : .leading)
        .frame(height: 28)
        .background(shown ? Color.rowSelected : hovering ? Color.rowSelected.opacity(0.5) : .clear,
                    in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
        .padding(.horizontal, TabMetrics.margin)
        .contentShape(Rectangle())
        .onHover {
            hovering = $0
            over($0)
        }
    }
}

/// A tab's own menu.
private struct TabMenu: View {
    let state: MacState
    let tab: WorkspaceTab

    private var model: WorkspaceTabs { state.tabs.model }

    var body: some View {
        Button(tab.pinned ? "Unpin Tab" : "Pin Tab") { model.setPinned(tab.id, !tab.pinned) }
        if state.canPinToSidebar(tab) {
            let pinned = state.pinnedInSidebar(tab)
            Button(pinned ? "Unpin from Sidebar" : "Pin to Sidebar") { state.pinToSidebar(tab, !pinned) }
        }
        if model.beside == tab.id {
            Button("Close Split View") { model.unsplit() }
        } else {
            Button("Show Beside Chat") { model.split(tab.id, side: model.besideSide) }
        }
        if tab.content.hasWindow { Button("Open in New Window") { state.popOut(tab.id) } }
        Button("Change Icon…") { state.tabs.iconFor = tab.id }
        Divider()
        Button("Close Tab") { state.tabs.close(tab.id) }
        Button("Close Other Tabs") { state.tabs.closeOthers(keeping: tab.id) }
            .disabled(!model.tabs.contains { $0.id != tab.id && !$0.pinned })
    }
}

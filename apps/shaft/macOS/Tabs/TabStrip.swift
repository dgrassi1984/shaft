import AppKit
import SHAFTKit
import SwiftUI

/// The main window's tabs, under its toolbar: the chat's first, which never closes, the pinned ones small, the others
/// sharing the room, and + for the picker. A tab is dragged along the strip to its place, onto a side of the page to
/// show beside the chat, or out of the window to get one of its own.
struct TabStrip: View {
    let state: MacState
    let homeTitle: String
    let homeSymbol: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var model: WorkspaceTabs { state.tabs.model }
    private var layout: TabStripLayout { state.tabs.layout }

    var body: some View {
        HStack(spacing: 0) {
            HomeTab(title: homeTitle, symbol: homeSymbol, selected: model.homeVisible) { model.select(nil) }
                .padding(.leading, Design.Space.s8)
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    HStack(spacing: 0) {
                        ForEach(Array(model.tabs.enumerated()), id: \.element.id) { index, tab in
                            item(tab, at: index)
                        }
                    }
                    .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minX } action: { state.tabs.origin = $0 }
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
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { state.tabs.strip = $0 }
        .onDisappear { state.tabs.strip = .zero }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Tabs")
    }

    private func item(_ tab: WorkspaceTab, at index: Int) -> some View {
        let width = layout.width(at: index)
        let drag = state.tabs.drag?.id == tab.id ? state.tabs.drag : nil
        let shown = model.visible.contains(tab.id)
        return TabItem(tab: tab, shown: shown, beside: model.beside == tab.id, changed: state.changed(tab),
                       close: { state.tabs.close(tab.id) })
            .frame(width: width, height: TabStripLayout.height)
            .opacity(drag.map { $0.drop == .strip ? 1 : 0.4 } ?? 1)
            .offset(x: drag.map { $0.drop == .strip ? $0.point.x - state.tabs.origin - layout.x(at: index) - width / 2 : 0 } ?? 0)
            .zIndex(drag == nil ? 0 : 1)
            .animation(reduceMotion || drag != nil ? nil : Design.Motion.spring, value: index)
            .id(tab.id)
            .onTapGesture {
                if LinkWindows.click == .window { state.popOut(tab.id) } else { model.select(tab.id) }
            }
            .gesture(dragging(tab))
            .contextMenu { TabMenu(state: state, tab: tab) }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(state.changed(tab) ? "\(tab.title), changed" : tab.title)
            .accessibilityAddTraits(shown ? [.isButton, .isSelected] : .isButton)
            .accessibilityAction { model.select(tab.id) }
            .accessibilityAction(named: "Close Tab") { state.tabs.close(tab.id) }
            .accessibilityAction(named: "Show Beside Chat") { model.split(tab.id, side: model.besideSide) }
            .accessibilityActions {
                if tab.content.thread == nil { Button("Open in New Window") { state.popOut(tab.id) } }
            }
    }

    private func dragging(_ tab: WorkspaceTab) -> some Gesture {
        DragGesture(minimumDistance: 6, coordinateSpace: .global)
            .onChanged { value in
                let size = NSApp.windows.first(where: MacRoot.isMain)?.frame.size ?? .zero
                let drop = TabDrop.at(value.location, content: state.tabs.area, window: CGRect(origin: .zero, size: size))
                state.tabs.drag = TabDrag(id: tab.id, point: value.location, drop: drop)
                if drop == .strip {
                    let place = layout.index(at: value.location.x - state.tabs.origin, pinned: tab.pinned)
                    if model.tabs.firstIndex(where: { $0.id == tab.id }) != place { model.move(tab.id, to: place) }
                }
            }
            .onEnded { _ in
                let drop = state.tabs.drag?.drop ?? TabDrop.none
                state.tabs.drag = nil
                switch drop {
                case .leading: model.split(tab.id, side: .leading)
                case .trailing: model.split(tab.id, side: .trailing)
                case .window: state.popOut(tab.id, at: NSEvent.mouseLocation)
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
            HStack(spacing: Design.Space.s4) {
                Image(systemName: symbol).font(.caption)
                Text(title).font(.callout).lineLimit(1)
            }
            .foregroundStyle(selected ? Color.textPrimary : Color.textSecondary)
            .padding(.horizontal, Design.Space.s12)
            .frame(height: 28)
            .frame(maxWidth: 160)
            .background(selected ? Color.rowSelected : .clear,
                        in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
            .quietHitArea()
        }
        .buttonStyle(.plain)
        .fixedSize()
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
    @State private var hovering = false

    private var symbol: String {
        if beside { return "rectangle.split.2x1" }
        return switch tab.content {
        case .document: "doc.text"
        case .artifact: "rectangle.on.rectangle"
        case .meeting: "waveform"
        case .chat: "bubble.left"
        }
    }

    var body: some View {
        HStack(spacing: Design.Space.s4) {
            ZStack {
                if hovering && !tab.pinned {
                    Button(action: close) {
                        Image(systemName: "xmark").font(.caption2.weight(.semibold))
                            .frame(width: 16, height: 16).quietHitArea()
                    }
                    .buttonStyle(.plain)
                    .help("Close Tab (⌘W)")
                } else {
                    Image(systemName: symbol).font(.caption)
                }
            }
            .frame(width: 16, height: 16)
            .overlay(alignment: .topTrailing) {
                if changed { Circle().fill(Color.brand).frame(width: 6, height: 6).offset(x: 3, y: -2) }
            }
            if !tab.pinned {
                // A file's end tells files apart, a thread's beginning threads.
                Text(tab.title).font(.callout).lineLimit(1)
                    .truncationMode(tab.content.thread == nil ? .middle : .tail)
                Spacer(minLength: 0)
            }
        }
        .foregroundStyle(shown ? Color.textPrimary : Color.textSecondary)
        .padding(.horizontal, tab.pinned ? 0 : Design.Space.s8)
        .frame(maxWidth: .infinity)
        .frame(height: 28)
        .background(shown ? Color.rowSelected : hovering ? Color.rowSelected.opacity(0.5) : .clear,
                    in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
        .padding(.horizontal, 2)
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        .help(tab.content.pin?.path.map { "\(tab.title) · \($0)" }
              ?? tab.content.instance.map { "\(tab.title) · \($0)" } ?? tab.title)
    }
}

/// A tab's own menu.
private struct TabMenu: View {
    let state: MacState
    let tab: WorkspaceTab

    private var model: WorkspaceTabs { state.tabs.model }

    var body: some View {
        Button(tab.pinned ? "Unpin Tab" : "Pin Tab") { model.setPinned(tab.id, !tab.pinned) }
        if model.beside == tab.id {
            Button("Close Split View") { model.unsplit() }
        } else {
            Button("Show Beside Chat") { model.split(tab.id, side: model.besideSide) }
        }
        if tab.content.thread == nil { Button("Open in New Window") { state.popOut(tab.id) } }
        Divider()
        Button("Close Tab") { state.tabs.close(tab.id) }
        Button("Close Other Tabs") { state.tabs.closeOthers(keeping: tab.id) }
            .disabled(!model.tabs.contains { $0.id != tab.id && !$0.pinned })
    }
}

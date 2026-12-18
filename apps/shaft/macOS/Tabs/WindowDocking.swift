import AppKit
import SHAFTKit
import SwiftUI

extension View {
    /// A pop out window that goes back to the main window's tabs: its toolbar's Move to Tab, or the window dragged over
    /// the strip and let go there.
    func docksAsTab(_ state: MacState?, _ open: @escaping @MainActor (MacState) -> Void, shown: Bool = true) -> some View {
        modifier(WindowDocking(state: state, open: open, shown: shown))
    }
}

private struct WindowDocking: ViewModifier {
    let state: MacState?
    let open: @MainActor (MacState) -> Void
    let shown: Bool
    @State private var window: NSWindow?
    @State private var watcher: Task<Void, Never>?
    @State private var leaving = false

    func body(content: Content) -> some View {
        content
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                if let point = state?.tabs.popOutPoint {
                    state?.tabs.popOutPoint = nil
                    found.setFrameTopLeftPoint(NSPoint(x: point.x - 80, y: point.y + 14))
                }
            })
            .toolbar {
                if shown, state != nil {
                    ToolbarItem(placement: .primaryAction) {
                        Button(action: dock) { Label("Move to Tab", systemImage: "macwindow.on.rectangle") }
                            .help("Move to a tab of the main window")
                    }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didMoveNotification)) { note in
                guard let window, note.object as? NSWindow === window, watcher == nil,
                      NSEvent.pressedMouseButtons & 1 == 1 else { return }
                watcher = Task { await watch(window) }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.willCloseNotification)) { note in
                guard let window, note.object as? NSWindow === window, leaving, let state else { return }
                leaving = false
                open(state)
            }
            .onDisappear {
                watcher?.cancel()
                state?.tabs.docking = false
            }
    }

    /// The window server moves the window and keeps the button's release to itself: the pointer is read until it is up.
    /// Held over the strip a moment first, so a window merely carried across it stays a window.
    private func watch(_ window: NSWindow) async {
        defer {
            watcher = nil
            state?.tabs.docking = false
        }
        var over = 0
        while !Task.isCancelled, NSEvent.pressedMouseButtons & 1 == 1 {
            over = state?.overStrip(NSEvent.mouseLocation, carrying: window) == true ? over + 1 : 0
            let docking = over >= 8
            if state?.tabs.docking != docking { state?.tabs.docking = docking }
            do { try await Task.sleep(for: .milliseconds(30)) } catch { return }
        }
        if !Task.isCancelled, state?.tabs.docking == true { dock() }
    }

    /// The window closes as its own button closes it, so what it asks first is asked; the tab opens once it has gone.
    private func dock() {
        leaving = true
        window?.performClose(nil)
        // Still open past the few seconds its saves may take, with nothing asked: it stays, and a later close of its own
        // is not this move.
        Task {
            repeat { try? await Task.sleep(for: .seconds(5)) } while leaving && window?.attachedSheet != nil
            leaving = false
        }
    }
}

extension MacState {
    /// Whether `point` (on the screen) is over the main window's strip, or over its title bar while it has no tabs, with
    /// no other window but the one carried in between.
    func overStrip(_ point: NSPoint, carrying window: NSWindow) -> Bool {
        guard let main = NSApp.windows.first(where: MacRoot.isMain), main.isVisible, main !== window else { return false }
        let strip = tabs.strip.isEmpty
            ? CGRect(x: tabs.area.minX, y: 0, width: tabs.area.width, height: max(52, tabs.area.minY)) : tabs.strip
        let frame = NSRect(x: main.frame.minX + strip.minX, y: main.frame.maxY - strip.maxY,
                           width: strip.width, height: strip.height)
        guard frame.contains(point) else { return false }
        return NSWindow.windowNumber(at: point, belowWindowWithWindowNumber: window.windowNumber) == main.windowNumber
    }
}

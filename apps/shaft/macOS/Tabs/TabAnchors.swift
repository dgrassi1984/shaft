import AppKit
import SwiftUI

/// Where the tabs are in the window, asked of the window itself when the mouse is pressed. Positions noted earlier went
/// stale: the strip built again had its place wiped by the one it replaced, and no wheel press was ever on a tab
/// (1.0.48 to 1.0.57, 2026-12-18).
@MainActor
final class TabAnchors {
    private let views = NSHashTable<TabAnchorView>.weakObjects()

    fileprivate func add(_ view: TabAnchorView) { views.add(view) }

    /// The tab drawn at a point of the window (its own coordinates, from the bottom left). A tab scrolled out of the
    /// strip is not there.
    func tab(at point: NSPoint, in window: NSWindow) -> String? {
        views.allObjects.first {
            // A view that does not clip can have a visible part larger than itself: its neighbour's tab was closed.
            $0.window === window && !$0.isHiddenOrHasHiddenAncestor
                && $0.visibleRect.intersection($0.bounds).contains($0.convert(point, from: nil))
        }?.tab
    }

    /// The middle of a tab as drawn, in the window's own coordinates (the scripted driver presses there).
    func middle(of tab: String, in window: NSWindow) -> NSPoint? {
        guard let view = views.allObjects.first(where: { $0.window === window && $0.tab == tab }) else { return nil }
        return view.convert(NSPoint(x: view.bounds.midX, y: view.bounds.midY), to: nil)
    }
}

final class TabAnchorView: NSView {
    fileprivate(set) var tab = ""
    override func hitTest(_ point: NSPoint) -> NSView? { nil }
}

/// Behind a tab, as large as it is: the tab's place in the window.
struct TabAnchor: NSViewRepresentable {
    let tab: String
    let anchors: TabAnchors

    func makeNSView(context: Context) -> TabAnchorView {
        let view = TabAnchorView()
        view.tab = tab
        anchors.add(view)
        return view
    }

    func updateNSView(_ view: TabAnchorView, context: Context) { view.tab = tab }
}

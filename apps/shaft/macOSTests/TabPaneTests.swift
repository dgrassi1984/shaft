import AppKit
import SwiftUI
import Testing
import UniformTypeIdentifiers
import WebKit

/// Files dropped on the chat were swallowed by an artifact or a document kept in memory behind it (its tab not on
/// screen): AppKit gave the drag to that page's web view, drawn at opacity 0 in front of the chat.
@MainActor
struct TabPaneTests {
    @Test(arguments: [true, false])
    func aDragGoesToThePageOnScreenNotToAWebPageKeptBehindIt(chatShown: Bool) async throws {
        let size = CGSize(width: 400, height: 300)
        func pane(_ shown: Bool) -> TabPane {
            TabPane(shown: shown, chrome: shown ? .window : .hidden, size: size, x: 0, scenePhase: .active)
        }
        let host = NSHostingView(rootView: ZStack(alignment: .topLeading) {
            Color.white.onDrop(of: [.item], isTargeted: nil) { _ in true }.modifier(pane(chatShown))
            WebPage().modifier(pane(!chatShown))
        })
        host.frame = CGRect(origin: .zero, size: size)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host                                    // never ordered in: nothing shows on screen
        defer { window.close() }
        for _ in 0..<40 where picked(in: window) == nil {
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(25))
        }
        let view = try #require(picked(in: window))
        #expect((view is WKWebView) == !chatShown, "the drag goes to \(type(of: view))")
    }

    /// The view AppKit gives a dragged file to, by its own search; WebKit answers that apart from what a view registered,
    /// so no public call tells the same.
    private func picked(in window: NSWindow) -> NSView? {
        let selector = NSSelectorFromString("_findDragTargetFrom:")
        guard window.responds(to: selector) else { return nil }
        return window.perform(selector, with: DraggedFile())?.takeUnretainedValue() as? NSView
    }
}

/// As much of a drag (`NSDraggingInfo`) as that search reads.
@MainActor
private final class DraggedFile: NSObject {
    @objc let draggingLocation = NSPoint(x: 200, y: 150)
    @objc let draggingPasteboard: NSPasteboard = {
        let board = NSPasteboard(name: .init("SHAFT-tests-drop"))
        board.clearContents()
        board.writeObjects([URL(fileURLWithPath: "/etc/hosts") as NSURL])
        return board
    }()
}

private struct WebPage: NSViewRepresentable {
    func makeNSView(context: Context) -> WKWebView { WKWebView() }
    func updateNSView(_ view: WKWebView, context: Context) {}
}

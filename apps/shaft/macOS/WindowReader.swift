import AppKit
import SwiftUI

/// Hands the window a view is in to `found` (for `MacPresence` and Find).
struct WindowReader: NSViewRepresentable {
    var found: (NSWindow?) -> Void

    func makeNSView(context: Context) -> NSView {
        let view = WindowReaderView()
        view.found = found
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {
        (view as? WindowReaderView)?.found = found
    }

    final class WindowReaderView: NSView {
        var found: ((NSWindow?) -> Void)?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            found?(window)
        }
    }
}

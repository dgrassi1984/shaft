import AppKit
import SwiftUI

extension View {
    /// A pop-out window's Enter/Exit Full Screen in its toolbar (Esc leaves full screen), as artifacts and documents
    /// opened from the inspector have it.
    func popoutFullScreen() -> some View {
        modifier(PopoutFullScreen())
    }
}

private struct PopoutFullScreen: ViewModifier {
    @State private var window: NSWindow?
    @State private var fullScreen = false

    func body(content: Content) -> some View {
        content
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                fullScreen = found.styleMask.contains(.fullScreen)
            })
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        window?.toggleFullScreen(nil)
                    } label: {
                        Label(fullScreen ? "Exit Full Screen" : "Enter Full Screen",
                              systemImage: fullScreen ? "arrow.down.right.and.arrow.up.left"
                                                      : "arrow.up.left.and.arrow.down.right")
                    }
                    .help(fullScreen ? "Exit Full Screen" : "Enter Full Screen")
                }
            }
            .onExitCommand {
                if let window, window.styleMask.contains(.fullScreen) { window.toggleFullScreen(nil) }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didEnterFullScreenNotification)) { note in
                if let window, note.object as? NSWindow === window { fullScreen = true }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didExitFullScreenNotification)) { note in
                if let window, note.object as? NSWindow === window { fullScreen = false }
            }
    }
}

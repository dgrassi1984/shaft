import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

extension View {
    /// This view is a screen of the interaction log: when it shows, when it goes, and how long it was in front. The
    /// name is written in the source, never made from what the screen shows.
    func uxScreen(_ name: UXWord) -> some View { modifier(UXScreenModifier(name: name, visible: true)) }

    func uxScreen(_ name: UXWord, visible: Bool) -> some View {
        modifier(UXScreenModifier(name: name, visible: visible))
    }
}

private struct UXScreenModifier: ViewModifier {
    let name: UXWord
    let visible: Bool
    @Environment(\.pageChrome) private var chrome

    func body(content: Content) -> some View {
        content.background {
            if visible, chrome != .hidden { UXScreenMark(name: name).id(name) }
        }
    }
}

/// One screen's presence, with a state of its own.
#if os(iOS)
/// Asked of the view itself: the second page a collapsed split view pushes gets `onAppear` and at once `onDisappear`,
/// while it is on screen.
private struct UXScreenMark: UIViewRepresentable {
    let name: UXWord

    func makeUIView(context: Context) -> Mark { Mark(name: name) }

    func updateUIView(_ view: Mark, context: Context) {}

    final class Mark: UIView {
        private let name: UXWord
        private var token: UUID?

        init(name: UXWord) {
            self.name = name
            super.init(frame: .zero)
            isUserInteractionEnabled = false
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { fatalError("made in code only") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            if window == nil {
                // A push takes the page below out of the window and puts it back at once: only what stays out is gone.
                DispatchQueue.main.async { [self] in
                    guard window == nil else { return }
                    UXLog.shared.screenOut(token)
                    token = nil
                }
            } else if token == nil {
                token = UXLog.shared.screenIn(name)
            }
        }
    }
}
#else
private struct UXScreenMark: View {
    let name: UXWord
    @State private var token: UUID?

    var body: some View {
        Color.clear
            .allowsHitTesting(false)
            .accessibilityHidden(true)
            .onAppear { if token == nil { token = UXLog.shared.screenIn(name) } }
            .onDisappear {
                UXLog.shared.screenOut(token)
                token = nil
            }
    }
}
#endif

import MapKit
import SHAFTKit
import SwiftUI
import UIKit
import WebKit

/// The phone's conversations, a full-height panel that comes in from the leading side, where the button that opens it is,
/// over the chat it leaves in place. A swipe to the right anywhere on the chat opens it too; a tap on the strip of chat
/// beside it, a swipe back or a choice closes it. A sheet did this before: from the bottom, at half height, and its
/// presentation once kept the app busy for a minute laying out the list (2026-12-23).
///
/// `opens` is false where a screen is pushed over the chat: there a swipe is Back. The panel exists only while any of it
/// shows, so a closed drawer costs nothing as the chat streams.
struct PhoneDrawer<Page: View, Panel: View>: View {
    @Binding var isOpen: Bool
    let opens: Bool
    let page: Page
    let panel: Panel
    /// How much of the panel shows, 0 to 1.
    @State private var progress: CGFloat = 0
    @State private var mounted = false
    @State private var dragging = false
    @State private var window: CGFloat = 393
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    init(isOpen: Binding<Bool>, opens: Bool, @ViewBuilder page: () -> Page, @ViewBuilder panel: () -> Panel) {
        _isOpen = isOpen
        self.opens = opens
        self.page = page()
        self.panel = panel()
    }

    private var width: CGFloat { DrawerMotion.width(window: window) }

    var body: some View {
        ZStack(alignment: .leading) {
            page
                .accessibilityHidden(isOpen)
            if mounted {
                Color.black.opacity(0.4 * progress)
                    .ignoresSafeArea()
                    .contentShape(Rectangle())
                    .onTapGesture { isOpen = false }
                    .accessibilityHidden(true)      // the panel has its own Close
                panel
                    .frame(width: width)
                    .background(Color.elevated.ignoresSafeArea())
                    // The whole window's width away when closed: past the cutout too, with the phone on its side.
                    .offset(x: (progress - 1) * (progress > 0 ? width : window))
                    .accessibilityElement(children: .contain)
                    .accessibilityAddTraits(.isModal)
                    .accessibilityAction(.escape) { isOpen = false }
                    // Slid in once it is laid out: animated as it is inserted, it would just be there.
                    .onAppear { if isOpen { settle() } }
            }
        }
        .background {
            Color.clear.ignoresSafeArea()
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { window = $0 }
        }
        .gesture(DrawerPan(open: isOpen, enabled: isOpen || opens, changed: follow, ended: release))
        .onChange(of: isOpen) { _, open in
            if open {
                dismissKeyboard()
                guard mounted else { mounted = true; return }
            }
            settle()
        }
    }

    private func follow(_ translation: CGFloat) {
        if !dragging {
            dragging = true
            dismissKeyboard()
            mounted = true
        }
        progress = DrawerMotion.progress(open: isOpen, translation: translation, width: width)
    }

    /// The finger left: `velocity` nil when the system took the drag away, and the drawer goes back.
    private func release(_ velocity: CGFloat?) {
        guard dragging else { return }
        dragging = false
        let open = velocity.map { DrawerMotion.opens(progress: progress, velocity: $0, width: width) } ?? isOpen
        if open == isOpen { settle() } else { isOpen = open }
    }

    private func settle() {
        withAnimation(reduceMotion ? nil : Design.Motion.spring) {
            progress = isOpen ? 1 : 0
        } completion: {
            if !isOpen && !dragging { mounted = false }
        }
    }

    /// The composer's keyboard would stand over the list.
    private func dismissKeyboard() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
    }
}

/// The drag that moves the drawer. UIKit's, as SwiftUI's own cannot leave a touch to the scroll view, the row or the
/// text under it before it starts.
private struct DrawerPan: UIGestureRecognizerRepresentable {
    let open: Bool
    let enabled: Bool
    let changed: (CGFloat) -> Void
    let ended: (CGFloat?) -> Void

    func makeCoordinator(converter: CoordinateSpaceConverter) -> Coordinator { Coordinator() }

    func makeUIGestureRecognizer(context: Context) -> UIPanGestureRecognizer {
        let pan = UIPanGestureRecognizer()
        pan.maximumNumberOfTouches = 1
        pan.delegate = context.coordinator
        return pan
    }

    func updateUIGestureRecognizer(_ pan: UIPanGestureRecognizer, context: Context) {
        context.coordinator.open = open
        if pan.isEnabled != enabled { pan.isEnabled = enabled }
    }

    func handleUIGestureRecognizerAction(_ pan: UIPanGestureRecognizer, context: Context) {
        switch pan.state {
        case .began, .changed: changed(pan.translation(in: pan.view).x)
        case .ended: ended(pan.velocity(in: pan.view).x)
        case .cancelled, .failed: ended(nil)
        default: break
        }
    }

    @MainActor
    final class Coordinator: NSObject, UIGestureRecognizerDelegate {
        var open = false

        func gestureRecognizer(_ pan: UIGestureRecognizer, shouldReceive touch: UITouch) -> Bool {
            if !open, touch.location(in: nil).x <= DrawerMotion.edge { return true }
            var next = touch.view
            while let view = next, view !== pan.view {
                if Self.dragsSideways(view) { return false }
                next = view.superview
            }
            return true
        }

        func gestureRecognizerShouldBegin(_ recognizer: UIGestureRecognizer) -> Bool {
            guard let pan = recognizer as? UIPanGestureRecognizer else { return true }
            return DrawerMotion.begins(velocity: pan.velocity(in: pan.view), open: open)
        }

        /// A row's own swipe (Archive, Unpin) comes first; a row without one lets the drag close the drawer.
        func gestureRecognizer(_ pan: UIGestureRecognizer,
                               shouldRequireFailureOf other: UIGestureRecognizer) -> Bool {
            guard open, other is UIPanGestureRecognizer, let list = other.view as? UICollectionView else { return false }
            return other !== list.panGestureRecognizer
        }

        /// The feed and the list scroll once the drag is known not to be sideways.
        func gestureRecognizer(_ pan: UIGestureRecognizer,
                               shouldBeRequiredToFailBy other: UIGestureRecognizer) -> Bool {
            guard let scroll = other.view as? UIScrollView else { return false }
            return other === scroll.panGestureRecognizer
        }

        /// What already answers a sideways drag: a wide table or code block, a slider, a map, a page, text being edited.
        private static func dragsSideways(_ view: UIView) -> Bool {
            if let scroll = view as? UIScrollView, scroll.isScrollEnabled,
               scroll.contentSize.width > scroll.bounds.width + 1 { return true }
            return view is UISlider || view is MKMapView || view is WKWebView
                || (view is UITextInput && view.isFirstResponder)
        }
    }
}

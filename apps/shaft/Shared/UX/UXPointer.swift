import SHAFTKit
#if os(iOS)
import UIKit
import UIKit.UIGestureRecognizerSubclass
#else
import AppKit
#endif

/// Every tap, click, drag and scroll in the app's own windows, with its place in the window as a percentage: beside
/// the controls' own events it shows the taps that did nothing and the ones repeated. What is under the finger is not
/// recorded, and neither is any key: the keyboard's windows are left out, as a tap's place on a keyboard is a letter.
@MainActor
enum UXPointer {
    /// Below this movement (points) a touch is a tap.
    static let slop: CGFloat = 10
    /// A touch held this long (seconds) is a long press.
    static let hold: TimeInterval = 0.5

    /// What a touch that started at `from` and ended at `to` was.
    static func kind(from: CGPoint, to: CGPoint, seconds: TimeInterval) -> UXWord {
        if hypot(to.x - from.x, to.y - from.y) > slop { return "drag" }
        return seconds >= hold ? "press" : "tap"
    }

    static func percent(_ value: CGFloat, of size: CGFloat) -> UXValue {
        guard size > 0, value.isFinite else { return .int(0) }
        return .int(Int((min(max(value / size, 0), 1) * 100).rounded()))
    }

    static func record(_ name: UXWord, from: CGPoint, to: CGPoint, in size: CGSize, seconds: TimeInterval) {
        let x = percent(from.x, of: size.width), y = percent(from.y, of: size.height)
        let ms = Int(seconds * 1000)
        if name == "drag" || name == "scroll" {
            UXLog.shared.record(.pointer, name, ms: ms, ["x": x, "y": y, "dx": .int(Int(clamped(to.x - from.x))),
                                                         "dy": .int(Int(clamped(to.y - from.y)))])
        } else {
            UXLog.shared.record(.pointer, name, ms: ms, ["x": x, "y": y])
        }
    }

    private static func clamped(_ value: CGFloat) -> CGFloat {
        value.isFinite ? min(max(value, -1_000_000), 1_000_000) : 0
    }

    #if os(iOS)
    private static var watching = false

    /// Watch every window of the app, now and as each one shows.
    static func start() {
        guard !watching else { return }
        watching = true
        NotificationCenter.default.addObserver(forName: UIWindow.didBecomeVisibleNotification, object: nil,
                                               queue: .main) { note in
            let window = note.object as? UIWindow
            MainActor.assumeIsolated { if let window { watch(window) } }
        }
        for case let scene as UIWindowScene in UIApplication.shared.connectedScenes { scene.windows.forEach(watch) }
    }

    /// Only a plain window at the normal level, or one SwiftUI or the app defines. The keyboard, the text loupe and the
    /// edit menu draw in window classes UIKit defines for them, above that level.
    static func isWatched(_ window: UIWindow) -> Bool {
        guard window.windowLevel == .normal else { return false }
        return type(of: window) == UIWindow.self || Bundle(for: type(of: window)) != Bundle(for: UIWindow.self)
    }

    private static func watch(_ window: UIWindow) {
        guard isWatched(window), !(window.gestureRecognizers ?? []).contains(where: { $0 is UXTouchWatcher })
        else { return }
        window.addGestureRecognizer(UXTouchWatcher())
    }
    #else
    private static var monitor: Any?
    private static var down: (at: CGPoint, time: TimeInterval, window: Int)?
    private static var scroll: (at: CGPoint, start: TimeInterval, last: TimeInterval, dx: CGFloat, dy: CGFloat,
                                size: CGSize)?
    private static var scrollEnd: Task<Void, Never>?

    /// Watch the clicks and scrolls that reach this app's windows. Never a key.
    static func start() {
        guard monitor == nil else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseUp, .rightMouseDown,
                                                              .scrollWheel]) { event in
            if UXLog.shared.isOn { note(event) }
            return event
        }
    }

    private static func note(_ event: NSEvent) {
        guard let window = event.window, let size = window.contentView?.bounds.size else { return }
        // AppKit counts from the bottom: the log counts from the top, as iOS does.
        let at = CGPoint(x: event.locationInWindow.x, y: size.height - event.locationInWindow.y)
        switch event.type {
        case .leftMouseDown:
            down = (at, event.timestamp, window.windowNumber)
            // A control that tracks the mouse itself takes the mouse-up, so the press is recorded here.
            record(event.clickCount > 1 ? "doubleclick" : "tap", from: at, to: at, in: size, seconds: 0)
        case .leftMouseUp:
            guard let start = down, start.window == window.windowNumber else { return }
            down = nil
            let seconds = event.timestamp - start.time
            let name = kind(from: start.at, to: at, seconds: seconds)
            if name != "tap" { record(name, from: start.at, to: at, in: size, seconds: seconds) }
        case .rightMouseDown:
            record("rclick", from: at, to: at, in: size, seconds: 0)
        case .scrollWheel:
            guard event.scrollingDeltaX != 0 || event.scrollingDeltaY != 0 else { return }
            var now = scroll ?? (at, event.timestamp, event.timestamp, 0, 0, size)
            now.last = event.timestamp
            now.dx += event.scrollingDeltaX
            now.dy += event.scrollingDeltaY
            scroll = now
            if scrollEnd == nil { scrollEnd = Task { await endScroll() } }
        default: break
        }
    }

    /// One row for a whole scroll: it ends when no wheel event came for 0.4 s.
    private static func endScroll() async {
        while let current = scroll, ProcessInfo.processInfo.systemUptime - current.last < 0.4 {
            try? await Task.sleep(for: .milliseconds(200))
        }
        if let done = scroll {
            record("scroll", from: done.at, to: CGPoint(x: done.at.x + done.dx, y: done.at.y + done.dy), in: done.size,
                   seconds: done.last - done.start)
        }
        scroll = nil
        scrollEnd = nil
    }
    #endif
}

#if os(iOS)
/// Sees every touch of its window and takes none: it never recognises, delays or cancels anything, so the app's own
/// gestures work as without it.
final class UXTouchWatcher: UIGestureRecognizer, UIGestureRecognizerDelegate {
    private var touch: UITouch?
    private var began: (at: CGPoint, time: TimeInterval)?

    init() {
        super.init(target: nil, action: nil)
        cancelsTouchesInView = false
        delaysTouchesBegan = false
        delaysTouchesEnded = false
        requiresExclusiveTouchType = false
        delegate = self
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        guard touch == nil, let first = touches.first else { return }
        touch = first
        began = (first.location(in: view), first.timestamp)
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) { finish(touches) }

    // A scroll view takes the touch over and cancels it here: it is the drag of a scroll all the same.
    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent) { finish(touches) }

    override func reset() {
        touch = nil
        began = nil
    }

    private func finish(_ touches: Set<UITouch>) {
        guard let touch, touches.contains(touch) else { return }
        if let began, let view, UXLog.shared.isOn {
            let to = touch.location(in: view), seconds = touch.timestamp - began.time
            UXPointer.record(UXPointer.kind(from: began.at, to: to, seconds: seconds), from: began.at, to: to,
                             in: view.bounds.size, seconds: seconds)
        }
        state = .failed
    }

    override func canPrevent(_ other: UIGestureRecognizer) -> Bool { false }
    override func canBePrevented(by other: UIGestureRecognizer) -> Bool { false }
    override func shouldRequireFailure(of other: UIGestureRecognizer) -> Bool { false }
    override func shouldBeRequiredToFail(by other: UIGestureRecognizer) -> Bool { false }

    func gestureRecognizer(_ recognizer: UIGestureRecognizer,
                           shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }
}
#endif

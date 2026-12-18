import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#endif

extension View {
    /// Marks an artifact or document read at `version` only while it is genuinely in front of the operator: app active,
    /// window key or main, on screen, not covered, and not a hidden tab. Reports again if it returns to the front at an
    /// unreported version.
    func marksPageRead(instance: String, page: PageMarks.Page, version: String?, covered: Bool = false) -> some View {
        modifier(PageReadMark(instance: instance, page: page, version: version, covered: covered))
    }
}

private struct PageReadMark: ViewModifier {
    private struct Key: Equatable {
        let ready: Bool
        let instance: String
        let page: PageMarks.Page
        let version: String?
    }

    let instance: String
    let page: PageMarks.Page
    let version: String?
    let covered: Bool

    @Environment(InstancesStore.self) private var store: InstancesStore?
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.pageCovered) private var environmentCovered
    @State private var visible = false
    #if os(macOS)
    @State private var windowFront = PageWindowFront()
    #endif

    private var ready: Bool {
        guard visible, pageChrome != .hidden, !covered, !environmentCovered else { return false }
        #if os(macOS)
        return scenePhase != .background && windowFront.isFront
        #else
        return scenePhase == .active
        #endif
    }

    func body(content: Content) -> some View {
        content
            #if os(macOS)
            .background(WindowReader { windowFront.track($0) })
            #endif
            .onAppear {
                visible = true
                #if os(macOS)
                windowFront.recheck()
                #endif
            }
            .onDisappear {
                visible = false
            }
            .onChange(of: Key(ready: ready, instance: instance, page: page, version: version), initial: true) { _, key in
                guard key.ready, let version = key.version, !version.isEmpty, let store else { return }
                store.pageMarks.read(instance: key.instance, page: key.page, version: version)
            }
    }
}

#if os(macOS)
/// Tracks whether this view's own `NSWindow` is actively in front (the app active, the window key or main, visible,
/// not miniaturized, not hidden, and not fully occluded), matching `MacPresence`'s `.active` rule.
@MainActor
@Observable
private final class PageWindowFront {
    private(set) var isFront = false
    @ObservationIgnored private weak var window: NSWindow?
    @ObservationIgnored nonisolated(unsafe) private var observers: [NSObjectProtocol] = []

    deinit {
        observers.forEach(NotificationCenter.default.removeObserver)
    }

    func track(_ window: NSWindow?) {
        guard let window else {
            stop()
            return
        }
        defer { update(closing: false) }
        guard window !== self.window else { return }
        stop()
        self.window = window
        let center = NotificationCenter.default
        let names: [(Notification.Name, AnyObject?)] = [
            (NSApplication.didBecomeActiveNotification, nil), (NSApplication.didResignActiveNotification, nil),
            (NSApplication.didHideNotification, nil), (NSApplication.didUnhideNotification, nil),
            (NSWindow.didBecomeKeyNotification, window), (NSWindow.didResignKeyNotification, window),
            (NSWindow.didBecomeMainNotification, window), (NSWindow.didResignMainNotification, window),
            (NSWindow.didMiniaturizeNotification, window), (NSWindow.didDeminiaturizeNotification, window),
            (NSWindow.didChangeOcclusionStateNotification, window), (NSWindow.willCloseNotification, window),
        ]
        observers = names.map { name, object in
            center.addObserver(forName: name, object: object, queue: .main) { [weak self] note in
                let closing = note.name == NSWindow.willCloseNotification
                MainActor.assumeIsolated { self?.update(closing: closing) }
            }
        }
    }

    func recheck() { update(closing: false) }

    func stop() {
        observers.forEach(NotificationCenter.default.removeObserver)
        observers.removeAll()
        window = nil
        isFront = false
    }

    private func update(closing: Bool) {
        #if DEBUG
        switch MacDevSession.directory != nil ? ProcessInfo.processInfo.environment["SHAFT_DEV_PRESENCE"] : nil {
        case "front": isFront = !closing; return
        case "shown": isFront = false; return
        default: break
        }
        #endif
        guard let window, !closing, window.isVisible, !window.isMiniaturized, !NSApp.isHidden,
              window.occlusionState.contains(.visible) else {
            isFront = false
            return
        }
        isFront = NSApp.isActive && (window.isKeyWindow || window.isMainWindow)
    }
}
#endif

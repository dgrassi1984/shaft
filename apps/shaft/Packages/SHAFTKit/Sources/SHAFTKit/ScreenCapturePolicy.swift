import Foundation
#if os(macOS)
import CoreGraphics
#endif

public enum ScreenCapturePolicy {
    #if os(macOS)
    public static func localIdleTime() -> TimeInterval {
        CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!)
    }
    #endif

    static func wholeIdleSeconds(_ seconds: TimeInterval) -> Int {
        let limit = 999_999_999.0
        guard !seconds.isNaN else { return Int(limit) }
        return Int(min(max(seconds, 0), limit).rounded(.down))
    }

    /// The shareable windows are already ordered front to back.
    public static func frontWindow<Window>(
        in windows: [Window], appPID: Int32?, info: (Window) -> (pid: Int32?, layer: Int, frame: CGRect)
    ) -> Window? {
        guard let appPID else { return nil }
        return windows.first { window in
            let (pid, layer, frame) = info(window)
            return pid == appPID && layer == 0 && frame.width >= 100 && frame.height >= 60
        }
    }

    public static func display<Display>(
        for window: CGRect?, in displays: [Display], main: Display?, frame: (Display) -> CGRect
    ) -> Display? {
        guard let window else { return main }
        let centre = CGPoint(x: window.midX, y: window.midY)
        return displays.first { frame($0).contains(centre) } ?? main
    }

    public static func isNever(_ bundle: String?, in never: Set<String>) -> Bool {
        bundle.map(never.contains) ?? false
    }

    public static func excludedApplications<App>(
        in apps: [App], shaftPID: Int32, shaftBundle: String?, never: Set<String>,
        info: (App) -> (pid: Int32, bundle: String?)
    ) -> [App] {
        apps.filter { app in
            let (pid, bundle) = info(app)
            return pid == shaftPID || (shaftBundle != nil && bundle == shaftBundle) || isNever(bundle, in: never)
        }
    }

    public static func jpegSize(width: Int, height: Int) -> (width: Int, height: Int) {
        let longest = max(width, height)
        guard longest > 2048 else { return (width, height) }
        let scale = 2048.0 / Double(longest)
        return (max(1, Int((Double(width) * scale).rounded())), max(1, Int((Double(height) * scale).rounded())))
    }

    public static func jpegRetryQuality(bytes: Int) -> Double? {
        bytes > 4_000_000 ? 0.5 : nil
    }
}

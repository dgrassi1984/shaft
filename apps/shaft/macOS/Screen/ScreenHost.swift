import AppKit
import ImageIO
import Observation
@preconcurrency import ScreenCaptureKit
import SHAFTKit
import UniformTypeIdentifiers

/// The paired Mac app answers screen requests even while its windows are closed.
@MainActor @Observable
final class ScreenHost: NSObject {
    private(set) var isLinked = false
    private var client: APIClient?
    private var polling: Task<Void, Never>?
    private var previousApp: NSRunningApplication?
    private var screenSaverRunning = false

    private let host: String = {
        let key = "screen.hostID"
        let defaults = UserDefaults.standard
        if let stored = defaults.string(forKey: key) { return stored }
        let id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        defaults.set(id, forKey: key)
        return id
    }()

    func trackWorkspace() {
        let workspace = NSWorkspace.shared
        remember(workspace.frontmostApplication)
        workspace.notificationCenter.addObserver(self, selector: #selector(appActivated(_:)),
                                                  name: NSWorkspace.didActivateApplicationNotification, object: nil)
        let notifications = DistributedNotificationCenter.default()
        notifications.addObserver(self, selector: #selector(screenSaverChanged(_:)),
                                  name: .init("com.apple.screensaver.didstart"), object: nil)
        notifications.addObserver(self, selector: #selector(screenSaverChanged(_:)),
                                  name: .init("com.apple.screensaver.didstop"), object: nil)
    }

    @objc private func appActivated(_ notification: Notification) {
        remember(notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)
    }

    @objc private func screenSaverChanged(_ notification: Notification) {
        if notification.object as? String == "runFromPref" { return }
        screenSaverRunning = notification.name.rawValue == "com.apple.screensaver.didstart"
    }

    private func remember(_ app: NSRunningApplication?) {
        guard let app, !isSHAFT(app) else { return }
        previousApp = app
    }

    private func isSHAFT(_ app: NSRunningApplication) -> Bool {
        app.processIdentifier == ProcessInfo.processInfo.processIdentifier
            || (Bundle.main.bundleIdentifier != nil && app.bundleIdentifier == Bundle.main.bundleIdentifier)
    }

    func observe(_ model: AppModel) {
        let client = withObservationTracking {
            guard let session = model.session, session.isPaired, !session.isDemo else { return nil as APIClient? }
            return session.store?.client
        } onChange: { [weak self, weak model] in
            Task { @MainActor in
                if let model { self?.observe(model) }
            }
        }
        guard self.client !== client else { return }
        polling?.cancel()
        polling = nil
        self.client = client
        isLinked = false
        if let client {
            polling = Task { [weak self] in await self?.relay(client) }
        }
    }

    private func relay(_ client: APIClient) async {
        let device = String((Host.current().localizedName ?? "Mac").unicodeScalars.prefix(100))
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        var linkedPermission: Bool?
        var pendingAnswer: ScreenAnswer?
        var delay = 1

        while !Task.isCancelled {
            do {
                let permission = CGPreflightScreenCaptureAccess()
                if linkedPermission != permission {
                    try await client.linkScreen(host: host, device: device, version: String(version.unicodeScalars.prefix(100)),
                                                permission: permission)
                    try Task.checkCancellation()
                    linkedPermission = permission
                    isLinked = true
                }
                if let answer = pendingAnswer {
                    do {
                        try await client.answerScreen(answer)
                    } catch let error as APIError where error.status == 409 {
                        // The request expired or was already answered.
                    }
                    pendingAnswer = nil
                }
                do {
                    let idle = ScreenCapturePolicy.localIdleTime()
                    if let work = try await client.screenWork(host: host, idleSeconds: idle) {
                        try Task.checkCancellation()
                        pendingAnswer = await capture(work)
                    }
                    delay = 1
                } catch let error as APIError where error.status == 409 {
                    try Task.checkCancellation()
                    linkedPermission = nil
                    isLinked = false
                }
            } catch {
                if Task.isCancelled { return }
                linkedPermission = nil
                isLinked = false
                try? await Task.sleep(for: .seconds(delay))
                delay = min(delay * 2, 30)
            }
        }
    }

    private var isLocked: Bool {
        guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { return true }
        return screenSaverRunning || session["CGSSessionScreenIsLocked"] as? Bool == true
            || session["kCGSSessionOnConsoleKey"] as? Bool == false
    }

    private func capture(_ request: ScreenWork.Request) async -> ScreenAnswer {
        func failure(_ code: ScreenAnswer.Failure, _ message: String) -> ScreenAnswer {
            ScreenAnswer(host: host, id: request.id, error: code, message: message)
        }
        func unavailable() -> ScreenAnswer? {
            guard CGPreflightScreenCaptureAccess() else {
                return failure(.noPermission, "Screen Recording is off for SHAFT: the operator can turn it on in "
                               + "System Settings › Privacy & Security.")
            }
            return isLocked ? failure(.locked, "The Mac screen is locked or the screen saver is running.") : nil
        }
        if let problem = unavailable() { return problem }
        let scope = request.args.scope
        let never = Set(request.args.never)
        var front = NSWorkspace.shared.frontmostApplication
        if let app = front, isSHAFT(app) { front = previousApp }
        if front?.isTerminated == true { front = nil }
        let blocked = ScreenCapturePolicy.isNever(front?.bundleIdentifier, in: never)
        if scope == .window, blocked { return failure(.never, "The front app is on the never list.") }

        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            let window = ScreenCapturePolicy.frontWindow(in: content.windows, appPID: front?.processIdentifier) {
                ($0.owningApplication?.processID, $0.windowLayer, $0.frame)
            }
            let display = ScreenCapturePolicy.display(for: window?.frame, in: content.displays,
                main: content.displays.first { $0.displayID == CGMainDisplayID() }, frame: \.frame)
            let filter: SCContentFilter
            let configuration = SCStreamConfiguration()
            switch scope {
            case .window:
                guard let window else { return failure(.noWindow, "The front app has no window to capture.") }
                filter = SCContentFilter(desktopIndependentWindow: window)
                let scale = NSScreen.screens.first {
                    ($0.deviceDescription[.init("NSScreenNumber")] as? NSNumber)?.uint32Value == display?.displayID
                }?.backingScaleFactor ?? CGFloat(filter.pointPixelScale)
                configuration.width = Int((window.frame.width * scale).rounded())
                configuration.height = Int((window.frame.height * scale).rounded())
                configuration.ignoreShadowsSingleWindow = true
            case .screen:
                guard let display else { return failure(.failed, "SHAFT could not find a display to capture.") }
                let excluded = ScreenCapturePolicy.excludedApplications(
                    in: content.applications, shaftPID: ProcessInfo.processInfo.processIdentifier,
                    shaftBundle: Bundle.main.bundleIdentifier, never: never
                ) { ($0.processID, $0.bundleIdentifier) }
                filter = SCContentFilter(display: display, excludingApplications: excluded, exceptingWindows: [])
                let scale = CGFloat(filter.pointPixelScale)
                configuration.width = Int((display.frame.width * scale).rounded())
                configuration.height = Int((display.frame.height * scale).rounded())
            }

            try Task.checkCancellation()
            if let problem = unavailable() { return problem }
            let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            if let problem = unavailable() { return problem }
            let resized = try Self.resizeForJPEG(image)
            var jpeg = try Self.jpeg(resized, quality: 0.7)
            if let quality = ScreenCapturePolicy.jpegRetryQuality(bytes: jpeg.count) {
                jpeg = try Self.jpeg(resized, quality: quality)
            }
            return ScreenAnswer(host: host, id: request.id,
                                result: .init(jpeg: jpeg, scope: scope,
                                              app: blocked ? "" : front?.localizedName ?? "",
                                              bundle: blocked ? "" : front?.bundleIdentifier ?? "",
                                              title: blocked ? "" : window?.title ?? "",
                                              width: resized.width, height: resized.height))
        } catch {
            return unavailable() ?? failure(.failed, "SHAFT could not capture the screen.")
        }
    }

    private static func resizeForJPEG(_ image: CGImage) throws -> CGImage {
        let size = ScreenCapturePolicy.jpegSize(width: image.width, height: image.height)
        guard size != (image.width, image.height) else { return image }
        guard let context = CGContext(data: nil, width: size.width, height: size.height, bitsPerComponent: 8,
                                      bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { throw CaptureError.encoding }
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: 0, y: 0, width: size.width, height: size.height))
        guard let resized = context.makeImage() else { throw CaptureError.encoding }
        return resized
    }

    private static func jpeg(_ image: CGImage, quality: Double) throws -> Data {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw CaptureError.encoding }
        CGImageDestinationAddImage(destination, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        guard CGImageDestinationFinalize(destination) else { throw CaptureError.encoding }
        return data as Data
    }

    private enum CaptureError: Error { case encoding }
}

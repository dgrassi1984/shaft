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
    /// The window the operator shares with an instance, when he shares one.
    let shared = SharedWindow()
    @ObservationIgnored private var mustLink = false
    @ObservationIgnored private var linkedSharing: SharedWindow.Session?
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
        shared.isLocked = { [weak self] in self?.isLocked ?? true }
        shared.changed = { [weak self] in
            // At once, not at the next poll: the instance may answer his next message within a second.
            guard let self, let client else { return }
            mustLink = true
            Task { try? await self.link(client) }   // failed, the relay does it before it asks for work again
        }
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
        shared.stop()   // it was shared through the server left
        shared.isSupported = false
        if let client {
            polling = Task { [weak self] in await self?.relay(client) }
        }
    }

    private func link(_ client: APIClient) async throws {
        let device = String((Host.current().localizedName ?? "Mac").unicodeScalars.prefix(100))
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        let sharing = shared.session
        mustLink = false
        defer { if shared.session != sharing { mustLink = true } }
        let supported = try await client.linkScreen(
            host: host, device: device, version: String(version.unicodeScalars.prefix(100)),
            permission: CGPreflightScreenCaptureAccess(),
            sharing: sharing.map { .init(instance: $0.instance, app: $0.window.app) })
        linkedSharing = sharing
        guard self.client === client else { return }
        shared.isSupported = supported
        if shared.session != sharing { try await link(client) }   // changed meanwhile: the last word is the current one
    }

    private func relay(_ client: APIClient) async {
        var linkedPermission: Bool?
        var pendingAnswer: ScreenAnswer?
        var answersSession: SharedWindow.Session?
        var delay = 1

        while !Task.isCancelled {
            do {
                let permission = CGPreflightScreenCaptureAccess()
                if linkedPermission != permission || mustLink || linkedSharing != shared.session {
                    try await link(client)
                    try Task.checkCancellation()
                    linkedPermission = permission
                    isLinked = true
                }
                if let session = answersSession, session != shared.session, let answer = pendingAnswer {
                    pendingAnswer = answer.withdrawn()   // he stopped sharing before it was sent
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
                        // The Mac decides: an instance he shares a window with sees that window, also when the server had
                        // not heard of it yet.
                        let session = shared.session.flatMap { $0.instance == work.args.instance ? $0 : nil }
                        answersSession = session
                        pendingAnswer = session != nil || work.args.shared == true ? await sharedAnswer(work) : await capture(work)
                        if session == nil, shared.session?.instance == work.args.instance {   // shared while it was captured
                            pendingAnswer = pendingAnswer?.withdrawn()
                        }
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

    /// A request for the window the operator shares: that window, or a refusal; never another.
    private func sharedAnswer(_ request: ScreenWork.Request) async -> ScreenAnswer {
        func failure(_ code: ScreenAnswer.Failure, _ message: String) -> ScreenAnswer {
            ScreenAnswer(host: host, id: request.id, error: code, message: message)
        }
        if ScreenCapturePolicy.isNever(shared.session?.window.bundle, in: Set(request.args.never)) {
            return failure(.never, "The shared window's app is on the never list.")
        }
        do {
            switch request.op {
            case .point:
                return ScreenAnswer(host: host, id: request.id, pointer: try await shared.point(request.args))
            case .look:
                let seen = try await shared.look(request.args)
                let (image, jpeg) = try Self.encoded(seen.image)
                return ScreenAnswer(host: host, id: request.id,
                                    result: .init(jpeg: jpeg, scope: .shared, app: seen.window.app, bundle: seen.window.bundle,
                                                  title: seen.window.title, width: image.width, height: image.height,
                                                  lines: seen.lines))
            }
        } catch SharedWindow.Trouble.notShared {
            return failure(.notShared, "No window is shared with this instance.")
        } catch SharedWindow.Trouble.paused {
            return failure(.paused, "The shared window is out of sight.")
        } catch SharedWindow.Trouble.noPermission {
            return failure(.noPermission, "Screen Recording is off for SHAFT.")
        } catch {
            return failure(.failed, "SHAFT could not read the shared window.")
        }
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
            case .shared:
                return failure(.notShared, "No window is shared with this instance.")  // `sharedAnswer` answers these
            }

            try Task.checkCancellation()
            if let problem = unavailable() { return problem }
            let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            if let problem = unavailable() { return problem }
            let (resized, jpeg) = try Self.encoded(image)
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

    private static func encoded(_ image: CGImage) throws -> (image: CGImage, jpeg: Data) {
        let resized = try resizeForJPEG(image)
        let data = try jpeg(resized, quality: 0.7)
        guard let quality = ScreenCapturePolicy.jpegRetryQuality(bytes: data.count) else { return (resized, data) }
        return (resized, try jpeg(resized, quality: quality))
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

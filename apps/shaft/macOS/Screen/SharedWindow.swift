import AppKit
import Observation
@preconcurrency import ScreenCaptureKit
import SHAFTKit
import SwiftUI
import Vision

/// One window of this Mac that the operator shares with one instance, from Share a Window… until he stops. While it
/// lasts the instance's looks see only this window, no frame of it is kept, and it can outline a text in it
/// (screen_point). A panel says so the whole time, with Stop.
@MainActor @Observable
final class SharedWindow {
    struct Choice: Identifiable, Equatable {
        let id: CGWindowID
        let pid: pid_t
        let app: String
        let bundle: String
        let title: String
    }

    struct Session: Equatable {
        let id = UUID()   // the same window shared again is another session
        let instance: String
        let window: Choice
    }

    enum Trouble: Error { case notShared, paused, noPermission }

    private(set) var session: Session?
    /// The window is out of sight (minimised, hidden, another desktop, the screen locked): nothing is read meanwhile.
    private(set) var isPaused = false
    /// The server takes shared windows; false until it says so.
    var isSupported = false
    /// Told when sharing starts and stops, so the server knows at once.
    @ObservationIgnored var changed: () -> Void = {}
    @ObservationIgnored var isLocked: () -> Bool = { false }

    @ObservationIgnored private var watching: Task<Void, Never>?
    @ObservationIgnored private var pointer: Pointer?
    @ObservationIgnored private let outline = OutlinePanel()
    @ObservationIgnored private let sign = SharingPanel()

    /// What screen_point outlined: where, and what it looked like there.
    private struct Pointer {
        let id = UUID()
        let request: ScreenWork.Request.Arguments
        var place: CGRect          // in the window, points from its top left
        var size: CGSize           // of the window then
        var sample: [UInt8]
        let ends: ContinuousClock.Instant
        /// Its row no longer looks as it did: hidden until the text is found again.
        var isStale = false
        /// The window at the last check, and when it was last read, so one that stays as it is is read once.
        var last: [UInt8] = []
        var read: [UInt8] = []
        var checked = ContinuousClock.now
        var readAt = ContinuousClock.now
        /// How the text itself has looked while it was right: more than one when a cursor blinks in it.
        var looks: [[UInt8]] = []
        /// The windows over the place that show nothing there, and the place on screen this was true of.
        var seeThrough: Set<CGWindowID> = []
        var seenAt = CGRect.null
    }

    private static let pointerLasts: Duration = .seconds(25)

    // MARK: Start and stop

    /// The windows on screen he can choose from, front to back, without SHAFT's own and the apps never seen.
    static func choices(never: Set<String>) async throws -> [Choice] {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        return content.windows.compactMap { window in
            guard let app = window.owningApplication, window.windowLayer == 0,
                  window.frame.width >= 100, window.frame.height >= 60,
                  app.processID != ProcessInfo.processInfo.processIdentifier,
                  app.bundleIdentifier != Bundle.main.bundleIdentifier,
                  !ScreenCapturePolicy.isNever(app.bundleIdentifier, in: never) else { return nil }
            return Choice(id: window.windowID, pid: app.processID, app: app.applicationName, bundle: app.bundleIdentifier,
                          title: window.title ?? "")
        }
    }

    func start(_ window: Choice, with instance: String) {
        stop()
        session = Session(instance: instance, window: window)
        isPaused = false
        sign.show(self)
        changed()
        watching = Task { [weak self] in
            // Text recognition takes long the first time a Mac runs it: done now, not while he waits for a pointer.
            if let self, let image = try? await capture() { _ = try? await Self.read(image) }
            while !Task.isCancelled {
                guard let self else { return }
                await check()
                try? await Task.sleep(for: .milliseconds(pointer == nil ? 500 : 250))
            }
        }
        if let frame = Self.onScreen().first(where: { $0.id == window.id })?.frame {
            outline.show(frame.insetBy(dx: -2, dy: -2), note: "", for: .seconds(2))   // which one it is
        }
    }

    func stop() {
        guard session != nil else { return }
        watching?.cancel()
        watching = nil
        pointer = nil
        outline.hide()
        sign.hide()
        session = nil
        isPaused = false
        changed()
    }

    // MARK: What the instance asks

    /// The shared window as it is now, with the text read in it.
    func look(_ args: ScreenWork.Request.Arguments) async throws -> (image: CGImage, lines: [String], window: Choice) {
        let session = try current(args)
        let image = try await capture()
        let texts = try await Self.read(image).map(\.text)
        guard self.session == session else { throw Trouble.notShared }
        return (image, TextPointer.rows(texts), session.window)
    }

    func point(_ args: ScreenWork.Request.Arguments) async throws -> ScreenAnswer.Pointer {
        let session = try current(args)
        let bundle = session.window.bundle
        pointer = nil
        outline.hide()
        guard let frame = self.frame(of: session) else { throw Trouble.paused }
        let image = try await capture()
        let read = try await Self.place(of: args, in: image, size: frame.size)
        guard let place = read.place else {
            guard self.session == session else { throw Trouble.notShared }
            return .init(pointed: false, bundle: bundle, matches: read.matches)
        }
        guard self.session == session else { throw Trouble.notShared }
        var found = Pointer(request: args, place: place, size: frame.size, sample: Self.sample(image, place, of: frame.size),
                            ends: .now + Self.pointerLasts)
        found.looks = [Self.sample(image, place, of: frame.size, wholeRow: false)]
        found.seenAt = place.offsetBy(dx: frame.minX, dy: frame.minY)
        found.seeThrough = await seeThrough(at: found.seenAt, never: args.never)
        guard self.session == session else { throw Trouble.notShared }
        pointer = found
        await check()                                       // drawn where the window is by now
        guard self.session == session else { throw Trouble.notShared }
        guard outline.isShown else { throw Trouble.paused }  // covered, or it changed meanwhile: nothing is outlined
        return .init(pointed: true, bundle: bundle)
    }

    private func frame(of session: Session) -> CGRect? {
        Self.onScreen().first { $0.id == session.window.id }?.frame
    }

    private func current(_ args: ScreenWork.Request.Arguments) throws -> Session {
        guard let session, session.instance == args.instance else { throw Trouble.notShared }
        guard CGPreflightScreenCaptureAccess() else { throw Trouble.noPermission }
        if isLocked() || Self.onScreen().allSatisfy({ $0.id != session.window.id }) { throw Trouble.paused }
        return session
    }

    // MARK: While it is shared

    /// The window gone or the permission taken back ends it; out of sight pauses it; the outline follows it.
    private func check() async {
        guard let session else { return }
        guard CGPreflightScreenCaptureAccess() else { return stop() }
        let windows = Self.onScreen()
        guard let shown = windows.first(where: { $0.id == session.window.id && $0.pid == session.window.pid }) else {
            guard Self.exists(session.window) else { return stop() }
            isPaused = true
            outline.hide()
            return
        }
        isPaused = isLocked()
        guard !isPaused, let pointer else { return isPaused ? outline.hide() : () }
        guard ContinuousClock.now < pointer.ends else {
            self.pointer = nil
            return outline.hide()
        }
        await revalidate(pointer, in: shown, windows: windows)
    }

    private func revalidate(_ was: Pointer, in shown: ScreenWindow, windows: [ScreenWindow]) async {
        guard let session else { return }
        var now = was
        if shown.frame.size != now.size { now.isStale = true }
        if now.isStale { outline.hide() }
        // It follows a moving window at every check; what the window shows is looked at twice a second.
        guard outline.isShown == false || ContinuousClock.now - now.checked >= .milliseconds(450) else {
            return draw(now, in: shown.frame, windows: windows)
        }
        now.checked = .now
        let captured = try? await capture()
        guard owns(was) else { return }
        guard let image = captured else { return outline.hide() }
        if !now.isStale, SharedWindowPolicy.differs(Self.sample(image, now.place, of: now.size), now.sample) {
            now.isStale = true
            outline.hide()
        }
        // One changed cell hardly shows in its row's average: any change in the text itself is read, and only the same text
        // in the same place keeps the outline.
        let look = Self.sample(image, now.place, of: now.size, wholeRow: false)
        if !now.isStale, now.looks.allSatisfy({ SharedWindowPolicy.changed(look, $0) }) {
            let place = try? await Self.place(of: now.request, in: image, size: now.size).place
            guard owns(was) else { return }
            if let place, abs(place.minX - now.place.minX) < 6, abs(place.minY - now.place.minY) < 6 {
                now.looks = now.looks.suffix(3) + [look]
            } else {
                now.isStale = true
                outline.hide()
            }
        }
        if now.isStale {
            // Read again only once it holds still: scrolling, a resize or a page still loading.
            let whole = Self.sample(image, CGRect(origin: .zero, size: shown.frame.size), of: shown.frame.size)
            let still = !SharedWindowPolicy.differs(whole, now.last)
            now.last = whole
            if still, SharedWindowPolicy.changed(whole, now.read), now.read.isEmpty || .now - now.readAt >= .seconds(1) {
                now.read = whole
                now.readAt = .now
                if let place = try? await Self.place(of: now.request, in: image, size: shown.frame.size).place {
                    now.place = place
                    now.size = shown.frame.size
                    now.sample = Self.sample(image, place, of: shown.frame.size)
                    now.looks = [Self.sample(image, place, of: shown.frame.size, wholeRow: false)]
                    now.isStale = false
                }
            }
        }
        if !now.isStale {
            now.seenAt = now.place.offsetBy(dx: shown.frame.minX, dy: shown.frame.minY)
            now.seeThrough = await seeThrough(at: now.seenAt, never: now.request.never)
        }
        guard owns(was) else { return }
        pointer = now
        if now.isStale || isLocked() || ContinuousClock.now >= now.ends { return outline.hide() }
        let latest = Self.onScreen()
        guard let frame = self.frame(of: session), frame.size == now.size else {
            return outline.hide()
        }
        draw(now, in: frame, windows: latest)
    }

    /// False once sharing stopped or another pointer was asked for while this one was read: it must touch nothing then.
    private func owns(_ was: Pointer) -> Bool { session != nil && pointer?.id == was.id }

    private func draw(_ pointer: Pointer, in frame: CGRect, windows: [ScreenWindow]) {
        guard let session else { return }
        let place = pointer.place.offsetBy(dx: frame.minX, dy: frame.minY)
        if SharedWindowPolicy.isCovered(place, of: session.window.id, in: windows,
                                        except: ProcessInfo.processInfo.processIdentifier,
                                        seeThrough: place == pointer.seenAt ? pointer.seeThrough : []) {
            outline.hide()
        } else {
            outline.show(place.insetBy(dx: -4, dy: -3), note: pointer.request.note ?? "")
        }
    }

    #if DEBUG
    /// For the scripted runs (MacDevDriver).
    var devState: String {
        "shared \(session.map { "\($0.window.title) with \($0.instance)" } ?? "nothing"), paused \(isPaused), "
            + "outline \(outline.shownAt.map { "\($0)" } ?? "hidden")"
    }
    #endif

    // MARK: Reading the window

    /// Which windows over `spot` show nothing there: other tools keep a transparent window over the whole screen, and it
    /// covers nothing. Only that spot of them is used, only for its transparency, and never in an app never seen.
    private func seeThrough(at spot: CGRect, never: [String]) async -> Set<CGWindowID> {
        guard let session else { return [] }
        let over = SharedWindowPolicy.covering(spot, of: session.window.id, in: Self.onScreen(),
                                               except: ProcessInfo.processInfo.processIdentifier)
        guard !over.isEmpty,
              let content = try? await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        else { return [] }
        var clear: Set<CGWindowID> = []
        for one in over {
            guard let window = content.windows.first(where: { $0.windowID == one.id }), let app = window.owningApplication,
                  !ScreenCapturePolicy.isNever(app.bundleIdentifier, in: Set(never)) else { continue }
            let part = spot.intersection(window.frame).offsetBy(dx: -window.frame.minX, dy: -window.frame.minY)
            guard part.width >= 1, part.height >= 1 else { continue }
            // The whole window, cut here: `sourceRect` is not meant for the capture of one window.
            let configuration = SCStreamConfiguration()
            configuration.width = Int(window.frame.width.rounded())
            configuration.height = Int(window.frame.height.rounded())
            configuration.pixelFormat = kCVPixelFormatType_32BGRA
            configuration.backgroundColor = .clear
            configuration.ignoreShadowsSingleWindow = true
            configuration.showsCursor = false
            let filter = SCContentFilter(desktopIndependentWindow: window)
            if let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration),
               let cut = image.cropping(to: part.integral), Self.isClear(cut) { clear.insert(one.id) }
        }
        return clear
    }

    private static func isClear(_ image: CGImage) -> Bool {
        var alpha = [UInt8](repeating: 255, count: image.width * image.height)
        let drawn = alpha.withUnsafeMutableBytes { bytes -> Bool in
            guard let context = CGContext(data: bytes.baseAddress, width: image.width, height: image.height,
                                          bitsPerComponent: 8, bytesPerRow: image.width, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.alphaOnly.rawValue) else { return false }
            context.setBlendMode(.copy)
            context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
            return true
        }
        return drawn && alpha.allSatisfy { $0 == 0 }
    }

    private func capture() async throws -> CGImage {
        guard let session else { throw Trouble.notShared }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        guard let window = content.windows.first(where: {
            $0.windowID == session.window.id && $0.owningApplication?.processID == session.window.pid
        }) else { throw Trouble.paused }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let configuration = SCStreamConfiguration()
        configuration.width = Int((window.frame.width * CGFloat(filter.pointPixelScale)).rounded())
        configuration.height = Int((window.frame.height * CGFloat(filter.pointPixelScale)).rounded())
        configuration.ignoreShadowsSingleWindow = true
        configuration.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
        guard self.session == session else { throw Trouble.notShared }
        return image
    }

    private struct Read: Sendable {
        let text: ScreenText       // its frame in parts of the image, 0 to 1
        let found: RecognizedText
    }

    private nonisolated static func read(_ image: CGImage) async throws -> [Read] {
        var request = RecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false   // a figure or a code must be read as it is, not as a likely word
        let supported = request.supportedRecognitionLanguages
        let wanted = (Locale.preferredLanguages + ["en-US", "it-IT"]).map { Locale.Language(identifier: $0) }
        var chosen: [Locale.Language] = []
        for language in wanted {
            if let match = supported.first(where: { $0.languageCode == language.languageCode && $0.script == language.script })
                ?? supported.first(where: { $0.languageCode == language.languageCode }), !chosen.contains(match) {
                chosen.append(match)
            }
        }
        request.recognitionLanguages = chosen
        return try await request.perform(on: image).compactMap { observation in
            guard let found = observation.topCandidates(1).first else { return nil }
            return Read(text: .init(found.string, unit(observation.boundingBox)), found: found)
        }
    }

    private nonisolated static func unit(_ box: NormalizedRect) -> CGRect {
        box.toImageCoordinates(CGSize(width: 1, height: 1), origin: .upperLeft)
    }

    /// Where the asked text is in the window, in points; nil when it is not read there, or more than once: the rows with it are `matches`.
    private nonisolated static func place(of args: ScreenWork.Request.Arguments, in image: CGImage,
                                          size: CGSize) async throws -> (place: CGRect?, matches: [String]) {
        let read = try await read(image)
        let scale = CGAffineTransform(scaleX: size.width, y: size.height)
        let texts = read.map { ScreenText($0.text.text, $0.text.frame.applying(scale)) }
        switch TextPointer.find(args.text ?? "", row: args.row ?? "", column: args.column ?? "", in: texts) {
        case .none: return (nil, [])
        case .many(let rows): return (nil, rows)
        case .one(let hit):
            guard let range = hit.range, let part = read[hit.index].found.boundingBox(for: range) else {
                return (texts[hit.index].frame, [])
            }
            return (unit(part.boundingBox).applying(scale), [])
        }
    }

    /// A small grey picture of the whole row a place is on, to tell whether it still shows the same: a table scrolled by a
    /// row can show an equal cell in the same place. Without `wholeRow`, of the place alone.
    private static func sample(_ image: CGImage, _ place: CGRect, of size: CGSize, wholeRow: Bool = true) -> [UInt8] {
        guard size.width > 0, size.height > 0 else { return [] }
        let x = CGFloat(image.width) / size.width, y = CGFloat(image.height) / size.height
        let crop = CGRect(x: wholeRow ? 0 : place.minX * x, y: place.minY * y,
                          width: (wholeRow ? size.width : place.width) * x, height: place.height * y).integral
        guard let part = image.cropping(to: crop) else { return [] }
        let width = wholeRow ? 256 : 512, height = place.height < size.height / 2 ? 16 : 128
        var pixels = [UInt8](repeating: 0, count: width * height)
        let drawn = pixels.withUnsafeMutableBytes { bytes in
            guard let context = CGContext(data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8,
                                          bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            context.interpolationQuality = .medium
            context.draw(part, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        return drawn ? pixels : []
    }

    // MARK: The window server's list (places only: no picture is taken)

    private static func onScreen() -> [ScreenWindow] {
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
        return (list as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row[kCGWindowNumber as String] as? UInt32, let pid = row[kCGWindowOwnerPID as String] as? Int32,
                  let layer = row[kCGWindowLayer as String] as? Int,
                  let bounds = row[kCGWindowBounds as String] as? NSDictionary,
                  let frame = CGRect(dictionaryRepresentation: bounds) else { return nil }
            return ScreenWindow(id: id, pid: pid, layer: layer, frame: frame)
        }
    }

    private static func exists(_ window: Choice) -> Bool {
        // Every window, not only `.optionIncludingWindow`: that one leaves out a hidden or minimised window.
        let list = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] ?? []
        return list.contains {
            $0[kCGWindowNumber as String] as? CGWindowID == window.id && $0[kCGWindowOwnerPID as String] as? Int32 == window.pid
        }
    }
}

// MARK: - The panels

/// The outline over the shared window. It takes no clicks and never the focus.
@MainActor
private final class OutlinePanel {
    private var panel: NSPanel?
    private var hiding: Task<Void, Never>?
    private var drawn: OutlineView?
    private static let noteHeight: CGFloat = 24

    /// `place` is in the window server's coordinates: points from the top left of the main display.
    func show(_ place: CGRect, note: String, for time: Duration? = nil) {
        hiding?.cancel()
        let panel = self.panel ?? make()
        let words = String(note.prefix(60))
        let height = (NSScreen.screens.first?.frame.height ?? 0)
        let above: CGFloat = words.isEmpty ? 0 : Self.noteHeight
        let width = max(place.width, words.isEmpty ? 0 : 320)
        let frame = NSRect(x: place.minX, y: height - place.maxY, width: width, height: place.height + above)
        let view = OutlineView(size: place.size, note: words)
        if drawn != view {
            drawn = view
            panel.contentView = NSHostingView(rootView: view)
        }
        panel.setFrame(frame, display: true)
        panel.orderFrontRegardless()
        if let time {
            hiding = Task { [weak self] in
                do { try await Task.sleep(for: time) } catch { return }
                self?.hide()
            }
        }
    }

    var isShown: Bool { panel?.isVisible == true }

    /// Where it is on screen now, in AppKit's coordinates.
    var shownAt: NSRect? { panel?.isVisible == true ? panel?.frame : nil }

    func hide() {
        hiding?.cancel()
        hiding = nil
        panel?.orderOut(nil)
    }

    private func make() -> NSPanel {
        let panel = NSPanel(contentRect: .zero, styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: true)
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        self.panel = panel
        return panel
    }
}

private struct OutlineView: View, Equatable {
    let size: CGSize
    let note: String

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if !note.isEmpty {
                Text(verbatim: note)
                    .font(.callout.weight(.medium))
                    .lineLimit(1)
                    .padding(.horizontal, Design.Space.s8)
                    .frame(height: 22)
                    .background(.regularMaterial, in: Capsule())
                    .padding(.bottom, 2)
            }
            RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
                .strokeBorder(Color.brand, lineWidth: 3)
                .frame(width: size.width, height: size.height)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

/// "Example sees this window", with Stop, at the bottom of the screen as long as it is true.
@MainActor
private final class SharingPanel {
    private var panel: NSPanel?

    func show(_ shared: SharedWindow) {
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 420, height: 52),
                            styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: true)
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.contentView = NSHostingView(rootView: SharingView(shared: shared))
        if let screen = NSScreen.main?.visibleFrame {
            panel.setFrameOrigin(NSPoint(x: screen.midX - 210, y: screen.minY + 16))
        }
        #if DEBUG   // a scripted run shows nothing in front of the operator
        if ProcessInfo.processInfo.environment["SHAFT_DEV_DRIVE"] != nil {
            panel.setFrameOrigin(NSPoint(x: -30_000, y: -30_000))
        }
        #endif
        panel.orderFrontRegardless()
        self.panel = panel
    }

    func hide() {
        panel?.close()
        panel = nil
    }
}

private struct SharingView: View {
    let shared: SharedWindow

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            Image(systemName: shared.isPaused ? "pause.circle.fill" : "eye.circle.fill")
                .font(.title2)
                .foregroundStyle(shared.isPaused ? Color.textSecondary : Color.danger)
                .accessibilityHidden(true)
            if let session = shared.session {
                VStack(alignment: .leading, spacing: 0) {
                    Text(shared.isPaused ? "Paused: the window is out of sight" : "\(session.instance) can see one window")
                        .font(.headline)
                    Text(verbatim: session.window.title.isEmpty ? session.window.app
                         : "\(session.window.app) · \(session.window.title)")
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                }
                .lineLimit(1)
            }
            Spacer(minLength: 0)
            Button("Stop") { shared.stop() }
                .keyboardShortcut(.cancelAction)
        }
        .padding(.horizontal, Design.Space.s16)
        .frame(width: 420, height: 52)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
    }
}

/// Stop in the menu bar menu, while a window is shared.
struct SharedWindowMenuItems: View {
    let shared: SharedWindow

    var body: some View {
        if let session = shared.session {
            Divider()
            Button("Stop Sharing \(session.window.app) with \(session.instance)") { shared.stop() }
        }
    }
}

extension EnvironmentValues {
    @Entry var sharedWindow: SharedWindow? = nil
}

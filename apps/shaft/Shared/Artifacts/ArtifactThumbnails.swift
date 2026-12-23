import ImageIO
import os
import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers
import WebKit
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// The cards in all windows share this queue. Only a card still asking for an image can keep a render alive.
@MainActor
final class ArtifactThumbnails {
    static let shared = ArtifactThumbnails()
    private static let log = Logger(subsystem: "SHAFT", category: "ArtifactThumbnails")

    struct Key: Hashable {
        let session: UUID
        let id: String
        let version: String
        let dark: Bool

        init(client: APIClient, item: ArtifactsLibraryItem, scheme: ColorScheme) {
            session = client.thumbnailSessionID
            id = item.id
            version = item.thumbnailVersion
            dark = scheme == .dark
        }

        /// The same item drawn for the same appearance: its last image stays up while a newer version is drawn.
        func sameSubject(as other: Key) -> Bool {
            session == other.session && id == other.id && dark == other.dark
        }

        var memoryKey: NSString { "\(session)\n\(dark)\n\(version)\n\(id)" as NSString }
    }

    private typealias Subscriber = AsyncStream<CGImage?>.Continuation
    private final class Job {
        let key: Key
        let client: APIClient
        let item: ArtifactsLibraryItem
        var subscribers: [UUID: Subscriber] = [:]

        init(key: Key, client: APIClient, item: ArtifactsLibraryItem) {
            self.key = key
            self.client = client
            self.item = item
        }
    }

    private let memory = NSCache<NSString, CGImage>()
    private var failed: [Key: ContinuousClock.Instant] = [:]
    private var jobs: [Job] = []
    private var active: Job?
    private var worker: Task<Void, Never>?

    private init() {
        memory.totalCostLimit = 12_000_000
    }

    private func recentlyFailed(_ key: Key) -> Bool {
        let now = ContinuousClock.now
        failed = failed.filter { now - $0.value < .seconds(600) }
        return failed[key] != nil
    }

    func load(key: Key, item: ArtifactsLibraryItem, client: APIClient, show: (CGImage?) -> Void) async {
        guard !Task.isCancelled, client.thumbnailCache?.isValid != false else { return }
        if let image = memory.object(forKey: key.memoryKey) {
            show(image)
            return
        }
        if recentlyFailed(key) { show(nil); return }
        if let cached = await client.thumbnailCache?.load(id: key.id, version: key.version, dark: key.dark),
           let image = await Self.decode(cached.data) {
            guard !Task.isCancelled, client.thumbnailCache?.isValid != false else { return }
            show(image)
            if cached.current {
                remember(image, key: key)
                return
            }
        }
        guard !Task.isCancelled, client.thumbnailCache?.isValid != false else { return }
        // Another card may have finished while this one decoded its disk copy.
        if let image = memory.object(forKey: key.memoryKey) { show(image); return }
        if recentlyFailed(key) { show(nil); return }
        let stream = subscribe(key: key, item: item, client: client)
        for await image in stream {
            guard !Task.isCancelled, client.thumbnailCache?.isValid != false else { return }
            show(image)
        }
    }

    private func subscribe(key: Key, item: ArtifactsLibraryItem, client: APIClient) -> AsyncStream<CGImage?> {
        let job: Job
        if let active, active.key == key, !active.subscribers.isEmpty {
            job = active
        } else if let queued = jobs.first(where: { $0.key == key }) {
            job = queued
        } else {
            job = Job(key: key, client: client, item: item)
            jobs.append(job)
        }
        let id = UUID()
        let (stream, continuation) = AsyncStream<CGImage?>.makeStream()
        job.subscribers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { @MainActor in self?.unsubscribe(key: key, id: id) }
        }
        advance()
        return stream
    }

    private func unsubscribe(key: Key, id: UUID) {
        if let active, active.key == key, active.subscribers.removeValue(forKey: id) != nil {
            if active.subscribers.isEmpty { worker?.cancel() }
        } else if let index = jobs.firstIndex(where: { $0.key == key }) {
            jobs[index].subscribers.removeValue(forKey: id)
            if jobs[index].subscribers.isEmpty { jobs.remove(at: index) }
        }
    }

    private func advance() {
        guard active == nil, !jobs.isEmpty else { return }
        let job = jobs.removeFirst()
        active = job
        worker = Task {
            defer {
                for subscriber in job.subscribers.values { subscriber.finish() }
                active = nil
                worker = nil
                advance()
            }
            do {
                guard job.client.thumbnailCache?.isValid != false else { return }
                let image = try await render(job)
                try Task.checkCancellation()
                let document = job.item.kind == .document
                let bytes = try await Task.detached(priority: .utility) { try Self.jpeg(image, needsContent: document) }.value
                guard let decoded = await Self.decode(bytes) else { throw RenderError.snapshot }
                try Task.checkCancellation()
                guard job.client.thumbnailCache?.isValid != false else { return }
                await job.client.thumbnailCache?.store(bytes, id: job.key.id, version: job.key.version, dark: job.key.dark)
                try Task.checkCancellation()
                guard job.client.thumbnailCache?.isValid != false else { return }
                remember(decoded, key: job.key)
                for subscriber in job.subscribers.values { subscriber.yield(decoded) }
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                Self.log.error("Thumbnail failed: \(String(describing: error), privacy: .private)")
                // Failed reads and a missing window can be tried on reentry; broken rendering waits ten minutes.
                if !(error is APIError), (error as? RenderError) != .incompleteRead,
                   (error as? RenderError) != .unavailable {
                    failed[job.key] = ContinuousClock.now
                    for subscriber in job.subscribers.values { subscriber.yield(nil) }
                }
            }
        }
    }

    private func remember(_ image: CGImage, key: Key) {
        memory.setObject(image, forKey: key.memoryKey, cost: image.bytesPerRow * image.height)
    }

    private static nonisolated func decode(_ data: Data) async -> CGImage? {
        await Task.detached(priority: .utility) {
            guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil as CGImage? }
            return CGImageSourceCreateImageAtIndex(source, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary)
        }.value
    }

    private static nonisolated func jpeg(_ image: CGImage, needsContent: Bool) throws -> Data {
        let bytes = NSMutableData()
        guard let bitmap = CGContext(data: nil, width: 640, height: 400, bitsPerComponent: 8, bytesPerRow: 0,
                                     space: CGColorSpaceCreateDeviceRGB(),
                                     bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { throw RenderError.snapshot }
        bitmap.draw(image, in: CGRect(x: 0, y: 0, width: 640, height: 400))
        // ImageRenderer can return an image even when a view could not actually draw its contents.
        if needsContent, let data = bitmap.data {
            let pixels = UnsafeBufferPointer(start: data.assumingMemoryBound(to: UInt32.self),
                                             count: bitmap.bytesPerRow / 4 * bitmap.height)
            guard let first = pixels.first, pixels.contains(where: { $0 != first }) else {
                throw RenderError.snapshot
            }
        }
        guard let output = bitmap.makeImage(),
              let destination = CGImageDestinationCreateWithData(bytes, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw RenderError.snapshot }
        CGImageDestinationAddImage(destination, output, [kCGImageDestinationLossyCompressionQuality: 0.8] as CFDictionary)
        guard CGImageDestinationFinalize(destination) else { throw RenderError.snapshot }
        return bytes as Data
    }

    private enum RenderError: Error, Equatable {
        case rules, snapshot, timeout, unavailable, incompleteRead
    }

    private func render(_ job: Job) async throws -> CGImage {
        let item = job.item
        let client = job.client
        let scheme: ColorScheme = job.key.dark ? .dark : .light
        if item.kind == .document, let path = item.pin.path {
            let doc = try await client.doc(item.instance, path: path)
            guard item.pin.version.isEmpty || doc.sha == item.pin.version else { throw CancellationError() }
            let source = await Task.detached(priority: .utility) { ThumbnailContent.document(doc.text) }.value
            try Task.checkCancellation()
            guard client.thumbnailCache?.isValid != false else { throw CancellationError() }
            let renderer = ImageRenderer(content:
                MarkdownText(source: source)
                    .environment(\.fitDocumentTables, true)
                    .padding(Design.Space.s24)
                    .frame(width: 640, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(width: 640, height: 400, alignment: .topLeading)
                    .clipped()
                    .background(Color.canvas)
                    .environment(\.colorScheme, scheme)
                    .environment(\.dynamicTypeSize, .large)
            )
            guard let image = renderer.cgImage else { throw RenderError.snapshot }
            return image
        }

        let page = try await client.artifactPage(item.instance, slug: item.pin.slug)
        try Task.checkCancellation()
        guard item.pin.version.isEmpty || page.version == item.pin.version else { throw CancellationError() }
        guard let rules = try await ArtifactWebView.compileRules() else { throw RenderError.rules }
        try Task.checkCancellation()
        var host = ArtifactWebView(page: page, rules: rules, openLink: { _ in })
        var readFailure: Error?
        var stateRead: Task<String, Error>?
        var pendingReads = 0
        var closed = false
        defer {
            closed = true
            stateRead?.cancel()
        }
        host.stateStore = { request in
            guard !closed else { throw CancellationError() }
            pendingReads += 1
            defer { pendingReads -= 1 }
            do {
                return try await ThumbnailContent.state(request) {
                    if stateRead == nil {
                        stateRead = Task { try await client.artifactState(item.instance, slug: item.pin.slug).json }
                    }
                    guard let stateRead else { throw CancellationError() }
                    return try await stateRead.value
                }
            } catch {
                readFailure = error
                throw error
            }
        }
        if item.kind == .deck {
            let state = try await client.deck(item.instance, slug: item.pin.slug)
            try Task.checkCancellation()
            guard state.version == page.version else { throw CancellationError() }
            guard let slide = state.order.first(where: { !state.skipped.contains($0) }) else {
                throw RenderError.snapshot
            }
            // The page already embeds its images. The separate deck state has the presentation order but no bytes.
            host.page.threads = []
            host.deckState = state
            host.deckHTMLVersion = state.version
            host.deckMode = .present
            host.deckJump = DeckJump(slide: slide)
        }
        guard client.thumbnailCache?.isValid != false else { throw CancellationError() }
        return try await snapshot(host, scheme: scheme, readFailure: {
            readFailure ?? (pendingReads > 0 ? RenderError.incompleteRead : nil)
        })
    }

    /// The timer can tear down the view even if WebKit never answers a JavaScript or snapshot request.
    private func snapshot(_ artifact: ArtifactWebView, scheme: ColorScheme, readFailure: () -> Error?) async throws -> CGImage {
        let coordinator = artifact.makeCoordinator()
        let view = artifact.makeWebView(coordinator, captureKeys: false, thumbnail: true)
        let host = try Host(view, scheme: scheme)
        defer {
            view.stopLoading()
            coordinator.discardEdits()
            coordinator.dismantle(view)
            view.navigationDelegate = nil
            view.uiDelegate = nil
            host.close()
        }
        coordinator.update(artifact, in: view)
        let (results, result) = AsyncThrowingStream<CGImage, Error>.makeStream()
        let render = Task { [weak view] in
            do {
                while !coordinator.finishedLoad {
                    if let failure = coordinator.loadFailure { throw failure }
                    try await Task.sleep(for: .milliseconds(50))
                }
                if let slide = artifact.deckJump?.slide {
                    while !(try await coordinator.slidePainted(slide)) {
                        try await Task.sleep(for: .milliseconds(50))
                    }
                } else {
                    try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                        guard let view else { continuation.resume(throwing: CancellationError()); return }
                        view.callAsyncJavaScript(
                            "await document.fonts.ready; window.scrollTo(0, 0); return true;",
                            arguments: [:], in: nil, in: .page,
                            completionHandler: { reply in
                                continuation.resume(with: reply.map { _ in () })
                            })
                    }
                }
                try await Task.sleep(for: .milliseconds(700))
                let image = try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<CGImage, Error>) in
                    guard let view else { continuation.resume(throwing: CancellationError()); return }
                    let configuration = WKSnapshotConfiguration()
                    configuration.rect = view.bounds
                    configuration.snapshotWidth = 640
                    view.takeSnapshot(with: configuration) { snapshot, error in
                        if let error { continuation.resume(throwing: error); return }
                        #if os(macOS)
                        let image = snapshot?.cgImage(forProposedRect: nil, context: nil, hints: nil)
                        #else
                        let image = snapshot?.cgImage
                        #endif
                        guard let image else { continuation.resume(throwing: RenderError.snapshot); return }
                        continuation.resume(returning: image)
                    }
                }
                try Task.checkCancellation()
                result.yield(image)
                result.finish()
            } catch { result.finish(throwing: error) }
        }
        let timer = Task {
            do {
                try await Task.sleep(for: .seconds(12))
                result.finish(throwing: RenderError.timeout)
            } catch {}
        }
        defer { render.cancel(); timer.cancel(); result.finish() }
        do {
            var iterator = results.makeAsyncIterator()
            guard let image = try await iterator.next() else { throw CancellationError() }
            if let failure = readFailure() { throw failure }
            return image
        } catch {
            if let failure = readFailure() { throw failure }
            throw error
        }
    }

    /// WebKit needs a window to lay out the page, as in DocumentPrinter.Host. It never gets focus.
    @MainActor
    private final class Host {
        let view: WKWebView
        #if os(macOS)
        private let window: NSWindow
        #endif

        init(_ view: WKWebView, scheme: ColorScheme) throws {
            self.view = view
            #if os(macOS)
            window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 1024, height: 640),
                              styleMask: .borderless, backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.appearance = NSAppearance(named: scheme == .dark ? .darkAqua : .aqua)
            view.appearance = window.appearance
            view.underPageBackgroundColor = NSColor(Color.canvas)
            view.frame = window.contentLayoutRect
            window.contentView = view
            #else
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            guard let window = scenes.filter({ $0.activationState == .foregroundActive })
                .flatMap(\.windows).first(where: \.isKeyWindow)
                ?? scenes.flatMap(\.windows).first(where: \.isKeyWindow) else { throw RenderError.unavailable }
            view.overrideUserInterfaceStyle = scheme == .dark ? .dark : .light
            view.underPageBackgroundColor = UIColor(Color.canvas)
            view.backgroundColor = UIColor(Color.canvas)
            view.isOpaque = true
            view.frame = CGRect(x: 0, y: 0, width: 1024, height: 640)
            view.alpha = 0.01
            view.isUserInteractionEnabled = false
            view.accessibilityElementsHidden = true
            window.insertSubview(view, at: 0)
            #endif
        }

        func close() {
            #if os(macOS)
            window.contentView = nil
            window.close()
            #else
            view.removeFromSuperview()
            #endif
        }
    }
}

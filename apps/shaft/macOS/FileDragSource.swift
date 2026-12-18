import AppKit
import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

/// A file URL reaches browser upload fields as well as native apps. An uncached file needs a promise instead.
@MainActor
struct FileDragWriter {
    let name: String
    let cached: URL?
    let fetch: @Sendable () async throws -> URL
    let failed: @MainActor @Sendable (String) -> Void

    var type: UTType {
        UTType(filenameExtension: (AttachmentLoader.safeName(name) as NSString).pathExtension) ?? .data
    }

    func writer() -> NSPasteboardWriting {
        if let cached { return cached as NSURL }
        let delegate = FileDragPromise(name: AttachmentLoader.safeName(name), fetch: fetch, failed: failed)
        let provider = NSFilePromiseProvider(fileType: type.identifier, delegate: delegate)
        // The delegate is weak. Keep it with the provider even after the drag session ends.
        provider.userInfo = delegate
        return provider
    }

    #if DEBUG
    func drop(_ writer: NSPasteboardWriting, in folder: URL) {
        if let file = writer as? NSURL {
            do {
                let local = file as URL
                try FileManager.default.copyItem(at: local, to: folder.appending(path: local.lastPathComponent))
            } catch {
                if let failure = APIError.from(error) { failed(failure.message) }
            }
        } else if let provider = writer as? NSFilePromiseProvider, let delegate = provider.userInfo as? FileDragPromise {
            delegate.filePromiseProvider(provider, writePromiseTo: folder.appending(path: delegate.name)) { _ in }
        }
    }
    #endif
}

/// The receiver chooses the destination. Fetch through the loader, then copy off the main thread.
final class FileDragPromise: NSObject, NSFilePromiseProviderDelegate, Sendable {
    let name: String
    private let fetch: @Sendable () async throws -> URL
    private let failed: @MainActor @Sendable (String) -> Void
    private let queue = OperationQueue()

    init(name: String, fetch: @escaping @Sendable () async throws -> URL,
         failed: @escaping @MainActor @Sendable (String) -> Void) {
        self.name = name
        self.fetch = fetch
        self.failed = failed
    }

    func filePromiseProvider(_ filePromiseProvider: NSFilePromiseProvider, fileNameForType fileType: String) -> String {
        name
    }

    func operationQueue(for filePromiseProvider: NSFilePromiseProvider) -> OperationQueue { queue }

    func filePromiseProvider(_ filePromiseProvider: NSFilePromiseProvider, writePromiseTo url: URL,
                             completionHandler: @escaping @Sendable (Error?) -> Void) {
        Task {
            do {
                let local = try await fetch()
                queue.addOperation {
                    do {
                        try FileManager.default.copyItem(at: local, to: url)
                        completionHandler(nil)
                    } catch {
                        self.report(error)
                        completionHandler(error)
                    }
                }
            } catch {
                report(error)
                completionHandler(error)
            }
        }
    }

    private func report(_ error: Error) {
        if let failure = APIError.from(error) {
            Task { @MainActor in failed(failure.message) }
        }
    }
}

/// A transparent overlay takes the left mouse gesture. The SwiftUI button below still handles keyboard and VoiceOver.
final class FileDragSource: NSView, NSDraggingSource {
    var open: () -> Void = {}
    var drag: (FileDragSource, NSEvent) -> Void = { _, _ in }
    private var down: NSEvent?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func hitTest(_ point: NSPoint) -> NSView? {
        hitTest(point, event: NSApp?.currentEvent)
    }

    func hitTest(_ point: NSPoint, event: NSEvent?) -> NSView? {
        // A Control-click is a left click that opens the message's menu, so it goes to what is beneath.
        if event?.type == .leftMouseDown, event?.modifierFlags.contains(.control) == true { return nil }
        switch event?.type {
        case .leftMouseDown, .leftMouseDragged, .leftMouseUp: return super.hitTest(point)
        default: return nil
        }
    }

    override func mouseDown(with event: NSEvent) {
        down = event
    }

    override func mouseDragged(with event: NSEvent) {
        guard let down else { return }
        let start = down.locationInWindow
        let point = event.locationInWindow
        guard hypot(point.x - start.x, point.y - start.y) >= 4 else { return }
        self.down = nil
        drag(self, down)        // AppKit starts a drag from the mouse-down event
    }

    override func mouseUp(with event: NSEvent) {
        guard down != nil else { return }
        down = nil
        if bounds.contains(convert(event.locationInWindow, from: nil)) { open() }
    }

    func startDrag(_ file: FileDragWriter, image: NSImage, event: NSEvent) {
        let writer = file.writer()
        #if DEBUG
        if let folder = ProcessInfo.processInfo.environment["SHAFT_DEV_SAVE_DIR"] {
            file.drop(writer, in: URL(filePath: folder))
            return
        }
        #endif
        let item = NSDraggingItem(pasteboardWriter: writer)
        let point = convert(event.locationInWindow, from: nil)
        let size = image.size
        item.setDraggingFrame(NSRect(x: point.x - size.width / 2, y: point.y - size.height / 2,
                                     width: size.width, height: size.height), contents: image)
        beginDraggingSession(with: [item], event: event, source: self)
    }

    // The exported file is a copy. A move would remove the loader's cached file.
    nonisolated func operationMask(for context: NSDraggingContext) -> NSDragOperation { .copy }

    // Command asks for a move, which the mask refuses: without this the drop would be refused too.
    nonisolated func ignoreModifierKeys(for session: NSDraggingSession) -> Bool { true }

    nonisolated func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        operationMask(for: context)
    }
}

struct FileDragOverlay: ViewModifier {
    let attachment: Attachment
    let client: APIClient
    let preview: FilePreview
    let thumbnailSide: CGFloat
    let open: () -> Void
    @State private var hovering = false
    @Environment(\.displayScale) private var scale

    func body(content: Content) -> some View {
        content
            .overlay {
                Source(open: open) { view, event in
                    let loader = AttachmentLoader.shared
                    let file = FileDragWriter(name: attachment.name,
                                              cached: loader.cachedFile(attachment.url, client: client),
                                              fetch: { [attachment, client] in
                        try await AttachmentLoader.shared.file(attachment.url, name: attachment.name, client: client)
                    }, failed: { [attachment, preview] message in
                        preview.error = "Could not download \(attachment.name): \(message)"
                    })
                    let image: NSImage
                    if attachment.image,
                       let picture = loader.cachedThumbnail(attachment.url, client: client, side: thumbnailSide, scale: scale) {
                        image = NSImage(cgImage: picture, size: NSSize(width: CGFloat(picture.width) / scale,
                                                                      height: CGFloat(picture.height) / scale))
                    } else {
                        image = NSWorkspace.shared.icon(for: file.type)
                        image.size = NSSize(width: 48, height: 48)
                    }
                    view.startDrag(file, image: image, event: event)
                }
                .accessibilityHidden(true)
            }
            .onHover { hovering = $0 }
            .task(id: hovering && attachment.bytes <= 32 * 1024 * 1024 ? attachment : nil) {
                guard hovering, attachment.bytes <= 32 * 1024 * 1024 else { return }
                // A short pass over a file should not fetch it. A click or a drag reports any failure itself.
                do {
                    try await Task.sleep(for: .milliseconds(200))
                    try Task.checkCancellation()
                    _ = try await AttachmentLoader.shared.file(attachment.url, name: attachment.name, client: client)
                } catch { }
            }
    }

    private struct Source: NSViewRepresentable {
        let open: () -> Void
        let drag: (FileDragSource, NSEvent) -> Void

        func makeNSView(context: Context) -> FileDragSource {
            let view = FileDragSource()
            view.setAccessibilityElement(false)
            return view
        }

        func updateNSView(_ view: FileDragSource, context: Context) {
            view.open = open
            view.drag = drag
        }
    }
}

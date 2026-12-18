import AppKit
import Foundation
import Testing
import UniformTypeIdentifiers

@MainActor
struct FileDragSourceTests {
    @Test func aCachedFileIsDraggedAsItsURL() throws {
        let local = try AttachmentLoader.write(Data([1, 2, 3]), name: "report.pdf", key: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: local.deletingLastPathComponent()) }
        let file = FileDragWriter(name: "report.pdf", cached: local, fetch: { throw CancellationError() }, failed: { _ in })
        #expect((file.writer() as? NSURL) == local as NSURL)
    }

    @Test func anUncachedFilePromisesItsOwnSafeNameAndType() throws {
        let file = FileDragWriter(name: "folder/report.pdf", cached: nil, fetch: { throw CancellationError() },
                                  failed: { _ in })
        let provider = try #require(file.writer() as? NSFilePromiseProvider)
        let delegate = try #require(provider.delegate as? FileDragPromise)
        #expect(provider.fileType == UTType.pdf.identifier)
        #expect(delegate.filePromiseProvider(provider, fileNameForType: provider.fileType) == "folder_report.pdf")
        #expect(AttachmentLoader.safeName("folder/report.pdf") == "folder_report.pdf")
        #expect(delegate.operationQueue(for: provider) !== OperationQueue.main)
    }

    @Test func fulfillingAPromiseCopiesTheExactBytes() async throws {
        let bytes = Data([0, 1, 2, 255])
        let local = try AttachmentLoader.write(bytes, name: "report.pdf", key: UUID().uuidString)
        let folder = local.deletingLastPathComponent()
        defer { try? FileManager.default.removeItem(at: folder) }
        let destination = folder.appending(path: "copy.pdf")
        let file = FileDragWriter(name: "report.pdf", cached: nil, fetch: { local }, failed: { _ in })
        let provider = try #require(file.writer() as? NSFilePromiseProvider)
        let delegate = try #require(provider.delegate as? FileDragPromise)
        let error: Error? = await withCheckedContinuation { continuation in
            delegate.filePromiseProvider(provider, writePromiseTo: destination) { error in
                continuation.resume(returning: error)
            }
        }
        #expect(error == nil)
        #expect(try Data(contentsOf: destination) == bytes)
        #expect(try Data(contentsOf: local) == bytes)
    }

    private func event(_ type: NSEvent.EventType, x: CGFloat = 10, y: CGFloat = 10,
                       flags: NSEvent.ModifierFlags = []) throws -> NSEvent {
        try #require(NSEvent.mouseEvent(with: type, location: NSPoint(x: x, y: y), modifierFlags: flags, timestamp: 0,
                                        windowNumber: 0, context: nil, eventNumber: 0, clickCount: 1, pressure: 1))
    }

    @Test func aClickOpensWithoutDragging() throws {
        let view = FileDragSource(frame: NSRect(x: 0, y: 0, width: 100, height: 100))
        var opens = 0
        var drags = 0
        view.open = { opens += 1 }
        view.drag = { _, _ in drags += 1 }
        view.mouseDown(with: try event(.leftMouseDown))
        view.mouseDragged(with: try event(.leftMouseDragged, x: 12))
        view.mouseUp(with: try event(.leftMouseUp, x: 12))
        #expect(opens == 1)
        #expect(drags == 0)
    }

    @Test func crossingTheThresholdDragsOnceWithoutOpening() throws {
        let view = FileDragSource(frame: NSRect(x: 0, y: 0, width: 100, height: 100))
        var opens = 0
        var drags = 0
        view.open = { opens += 1 }
        // Observe the real gesture without starting a system drag that would take over the pointer.
        view.drag = { _, _ in drags += 1 }
        view.mouseDown(with: try event(.leftMouseDown))
        view.mouseDragged(with: try event(.leftMouseDragged, x: 20))
        view.mouseDragged(with: try event(.leftMouseDragged, x: 30))
        view.mouseUp(with: try event(.leftMouseUp, x: 30))
        #expect(opens == 0)
        #expect(drags == 1)
    }

    @Test func theOverlayOnlyHitsForLeftMouseEvents() throws {
        let parent = NSView(frame: NSRect(x: 0, y: 0, width: 100, height: 100))
        let view = FileDragSource(frame: parent.bounds)
        parent.addSubview(view)
        let point = NSPoint(x: 10, y: 10)
        #expect(view.hitTest(point, event: try event(.leftMouseDown)) === view)
        #expect(view.hitTest(point, event: try event(.rightMouseDown)) == nil)
        // Control-click opens the message's menu, as a right-click does.
        #expect(view.hitTest(point, event: try event(.leftMouseDown, flags: .control)) == nil)
    }

    @Test func aDragAlwaysOffersACopy() {
        let view = FileDragSource()
        #expect(view.operationMask(for: .withinApplication) == .copy)
        #expect(view.operationMask(for: .outsideApplication) == .copy)
    }
}

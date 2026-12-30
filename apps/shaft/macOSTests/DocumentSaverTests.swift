import Foundation
import os
import Testing

/// Download on a document's row saves it under its own name: never under a path, never nameless.
struct DocumentSaverTests {
    @Test func theServersNameWinsElseThePathsLastPart() {
        #expect(SavedDocument.name("plan.md", path: "q4/old-name.md") == "plan.md")
        #expect(SavedDocument.name(nil, path: "q4/sub/notes.md") == "notes.md")
        #expect(SavedDocument.name("", path: "readme.md") == "readme.md")
    }

    @Test func aNameIsNeverAPathOrEmpty() {
        #expect(SavedDocument.name("a/b.md", path: "x.md") == "a_b.md")
        #expect(SavedDocument.name(nil, path: "") == "document")
    }

    @Test func theBytesAreWrittenAsTheyCame() throws {
        let bytes = Data("# Plan\n\nè ✓\n".utf8)
        let wrapper = FileWrapper(regularFileWithContents: SavedDocument(data: bytes, name: "plan.md").data)
        #expect(wrapper.regularFileContents == bytes)
    }

    /// An artifact's pop out saves the page it shows: the bytes it holds, under `<slug>.html`, waiting for the panel.
    @MainActor @Test func anArtifactsPageIsSavedAsItsSlugDotHTML() {
        let saver = DocumentSaver()
        let page = Data("<!doctype html><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'\">".utf8)
        saver.save(page, name: "chart.html")
        #expect(saver.file?.name == "chart.html")
        #expect(saver.file?.data == page)
        saver.save(page, name: "a/b.html")
        #expect(saver.file?.name == "a_b.html")
    }

    @MainActor @Test(arguments: [true, false])
    func cancellingAWarningReleasesItsBytes(bindingClearsFirst: Bool) throws {
        let saver = DocumentSaver()
        let released = OSAllocatedUnfairLock(initialState: false)
        saver.save(trackedBytes(released), name: "archive.zip", warning: "A file is missing.")
        let warned = try #require(saver.warned)

        if bindingClearsFirst { saver.problem = nil }
        #expect(!released.withLock { $0 })
        saver.dropWarned(warned)
        #expect(saver.problem == nil)
        if !bindingClearsFirst { saver.problem = nil }

        #expect(saver.file == nil)
        #expect(released.withLock { $0 })
        #expect(warned.document == nil)
    }

    @MainActor @Test(arguments: [true, false])
    func savingAfterAWarningKeepsItsBytesUntilThePanelCloses(bindingClearsFirst: Bool) throws {
        let saver = DocumentSaver()
        let released = OSAllocatedUnfairLock(initialState: false)
        saver.save(trackedBytes(released), name: "archive.zip", warning: "A file is missing.")
        let warned = try #require(saver.warned)

        if bindingClearsFirst { saver.problem = nil }
        saver.saveWarned(warned)
        #expect(saver.problem == nil)
        if !bindingClearsFirst { saver.problem = nil }

        #expect(saver.file?.name == "archive.zip")
        #expect(saver.file?.data == Data(repeating: 0xA5, count: 4096))
        #expect(!released.withLock { $0 })
        saver.file = nil
        #expect(released.withLock { $0 })
        #expect(warned.document == nil)
    }

    @MainActor @Test func savingWithoutAWarningReleasesItsBytesWhenThePanelCloses() {
        let saver = DocumentSaver()
        let released = OSAllocatedUnfairLock(initialState: false)
        saver.save(trackedBytes(released), name: "archive.zip")

        #expect(saver.file?.name == "archive.zip")
        #expect(!released.withLock { $0 })
        saver.file = nil
        #expect(released.withLock { $0 })
    }

    private func trackedBytes(_ released: OSAllocatedUnfairLock<Bool>) -> Data {
        let count = 4096
        let bytes = UnsafeMutableRawPointer.allocate(byteCount: count, alignment: 1)
        bytes.initializeMemory(as: UInt8.self, repeating: 0xA5, count: count)
        return Data(bytesNoCopy: bytes, count: count, deallocator: .custom { pointer, _ in
            pointer.deallocate()
            released.withLock { $0 = true }
        })
    }
}

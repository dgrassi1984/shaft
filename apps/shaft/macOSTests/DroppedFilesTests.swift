import AppKit
import Testing
import UniformTypeIdentifiers

/// What a drop from Finder or a web page becomes in the composer.
@MainActor
struct DroppedFilesTests {
    private let folder: URL
    private let board = NSPasteboard(name: .init("SHAFT-test-\(UUID().uuidString)"))

    init() throws {
        folder = FileManager.default.temporaryDirectory.appending(path: "SHAFT-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    }

    private func dropped(_ url: URL) throws -> NSItemProvider {
        board.clearContents()
        board.writeObjects([url as NSURL])
        return try #require(ComposerNSTextView.dropAttachments(on: board).first)
    }

    @Test(arguments: ["report.pdf", "data.csv", "archive.zip", "four note.txt", "Makefile", "odd.zzq"])
    func aFileKeepsItsBytesAndName(name: String) async throws {
        defer { try? FileManager.default.removeItem(at: folder); board.releaseGlobally() }
        let url = folder.appending(path: name)
        let bytes = Data("the bytes of \(name)".utf8)
        try bytes.write(to: url)
        let loaded = try #require(await ItemImport.load(try dropped(url), index: 0))
        #expect(loaded.0 == bytes)
        #expect(loaded.1 == name)
    }

    /// It was attached as `folder.bin`, holding the folder's own address.
    @Test func aFolderIsToldFromAFileWithNoExtension() async throws {
        defer { try? FileManager.default.removeItem(at: folder); board.releaseGlobally() }
        let provider = try dropped(folder)
        #expect(await ItemImport.isFolder(provider))
        #expect(await ItemImport.load(provider, index: 0) == nil)
        let file = folder.appending(path: "Makefile")
        try Data("all:".utf8).write(to: file)
        #expect(await ItemImport.isFolder(try dropped(file)) == false)
    }

    /// Its address was typed into the field instead.
    @Test func aPictureDraggedFromAWebPageIsAttachedNotItsAddress() {
        defer { try? FileManager.default.removeItem(at: folder); board.releaseGlobally() }
        board.declareTypes([.png, .URL, .string], owner: nil)
        board.setData(Data([1, 2, 3]), forType: .png)
        board.setString("https://example.com/a.png", forType: .URL)
        board.setString("https://example.com/a.png", forType: .string)
        #expect(ComposerNSTextView.dropAttachments(on: board).count == 1)
        board.setString("a caption", forType: .string)
        #expect(ComposerNSTextView.dropAttachments(on: board).isEmpty, "text with a picture stays text")
    }

    @Test func nothingDroppedIsLeftOut() throws {
        defer { try? FileManager.default.removeItem(at: folder); board.releaseGlobally() }
        let url = folder.appending(path: "a.pdf")
        try Data([1]).write(to: url)
        _ = try dropped(url)
        let one = [NSItemProvider()], two = [NSItemProvider(), NSItemProvider()]
        #expect(ComposerNSTextView.dropAttachments(on: board, offered: one).first !== one[0], "the file itself")
        #expect(ComposerNSTextView.dropAttachments(on: board, offered: two) == two, "a promised file beside it")
        board.clearContents()
        #expect(ComposerNSTextView.dropAttachments(on: board, offered: one) == one)
    }
}

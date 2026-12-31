import Foundation
import Testing
@testable import SHAFTKit

struct MarkedPDFTests {
    private let origin = URL(string: "https://server.example")!

    private func scratch() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appending(path: "marks-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    private func draft(_ directory: URL, sha: String = "aa", cid: String? = "c1",
                       source: String = "/app/v1/file/chat/c1/2/0", origin: URL? = nil) throws -> MarkDraft {
        try MarkDraft(origin: origin ?? self.origin, instance: "example", cid: cid, source: source,
                      sha256: sha, directory: directory)
    }

    private func marks(_ directory: URL, origin: URL? = nil) throws -> URL {
        try LocalFiles.namespaced(directory.appending(path: "marks"), origin: origin ?? self.origin)
    }

    @Test func inkIsKeptPerFileUntilCleared() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory).save(Data([1, 2]), page: 3)
        try draft(directory).save(Data([4]), page: 12)
        #expect(try draft(directory).load() == [3: Data([1, 2]), 12: Data([4])])
        #expect(try draft(directory, sha: "bb").load().isEmpty)
        try draft(directory).save(nil, page: 3)
        #expect(try draft(directory).load() == [12: Data([4])])
        try draft(directory).clear()
        #expect(try draft(directory).load().isEmpty)
        try draft(directory).clear()   // nothing left to clear is not an error
    }

    @Test func aTryAgainKeepsItsIdAndNewInkGetsAnother() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        let draft = try draft(directory)
        try draft.save(Data([1]), page: 1)
        let first = try draft.mid(text: "ok", ink: [1: Data([1])])
        #expect(try self.draft(directory).mid(text: "ok", ink: [1: Data([1])]) == first)
        #expect(try self.draft(directory).lastText == "ok")
        // Ink that could not be kept on disk went out under the id of the ink before it, and the server took it as sent.
        #expect(try draft.mid(text: "ok", ink: [1: Data([2])]) != first)
        #expect(try draft.mid(text: "no", ink: [1: Data([1])]) != first)
    }

    /// The same file in two chats: one's ink was shown, and sent, in the other.
    @Test func inkStaysInTheChatItWasWrittenFor() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory, cid: "c1").save(Data([1]), page: 1)
        #expect(try draft(directory, cid: "c2").load().isEmpty)
        #expect(try draft(directory, cid: nil).load().isEmpty)
        #expect(try draft(directory, cid: "c1").load() == [1: Data([1])])
    }

    @Test func identicalPDFsFromDifferentSourcesKeepSeparateInk() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory, source: "/app/v1/file/chat/c1/2/0").save(Data([1]), page: 1)
        try draft(directory, source: "/app/v1/file/chat/c1/2/1").save(Data([2]), page: 1)
        #expect(try draft(directory, source: "/app/v1/file/chat/c1/2/0").load() == [1: Data([1])])
        #expect(try draft(directory, source: "/app/v1/file/chat/c1/2/1").load() == [1: Data([2])])
    }

    @Test func marksAreExcludedFromBackupWhenNewAndAtStartup() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory).save(Data([1]), page: 1)
        var all = try marks(directory)
        #expect(try all.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
        var included = URLResourceValues()
        included.isExcludedFromBackup = false
        try all.setResourceValues(included)
        MarkDraft.pruneAll(directory: directory)
        #expect(try marks(directory).resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
    }

    @Test func unreadablePagesAreReportedAndSurviveSentPageCleanup() async throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        let draft = try draft(directory)
        let ink = [1: Data([1]), 3: Data([3])]
        for (page, data) in ink { try draft.save(data, page: page) }
        let folder = try #require(FileManager.default.contentsOfDirectory(at: marks(directory),
                                                                         includingPropertiesForKeys: nil).first)
        for page in [2, 4] {
            try FileManager.default.createDirectory(at: folder.appending(path: "\(page).ink"),
                                                    withIntermediateDirectories: false)
        }
        var unreadable: Set<Int> = []
        let opened = try draft.load(unreadable: &unreadable)
        #expect(opened == ink)
        #expect(unreadable == [2, 4])
        let sent = [1: try #require(opened[1])]
        let server = StubServer { _ in .json(200, #"{"said":"sent","chat":"c1"}"#) }
        let mid = try draft.mid(text: "Signed", ink: sent)
        _ = try await server.client.sendMarked("example", MarkedPDF(
            mid: mid, text: "Signed", cid: "c1", source: "/app/v1/file/chat/c1/2/0", sha256: "aa",
            pageCount: 4, pages: sent))
        try draft.clear(sentPages: Set(sent.keys))
        unreadable = []
        let remaining = try draft.load(unreadable: &unreadable)
        #expect(remaining == [3: Data([3])])
        #expect(unreadable == [2, 4])
        #expect(draft.lastText == nil)
        try draft.clear()
        #expect(!FileManager.default.fileExists(atPath: folder.path))
    }

    @Test func theInkGoesPageByPageWithWhatItWasDrawnOn() async throws {
        let server = StubServer { _ in .json(200, #"{"said": "sent to example", "chat": "web-1", "file": null}"#) }
        let source = "/app/v1/file/chat/web-1/2/0"
        let answer = try await server.client.sendMarked("example", MarkedPDF(
            mid: "m-1", text: "Signed", cid: "web-1", source: source, sha256: MarkedPDF.digest(Data("abc".utf8)),
            pageCount: 12, pages: [11: Data([7]), 2: Data([9])]))
        #expect(answer.chat == "web-1")
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/example/marked")
        let form = try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
        #expect(form.field("mid") == "m-1")
        #expect(form.field("cid") == "web-1")
        #expect(form.field("source") == source)
        #expect(form.field("sha256") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        #expect(form.field("page_count") == "12")
        #expect(form.parts.compactMap(\.filename) == ["page-2.png", "page-11.png"])
    }

    /// Ink left behind may be a signature: it is not kept for good.
    @Test func startupPrunesOldInkAcrossServersAndKeepsRecentInk() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        let other = URL(string: "https://other.example")!
        try draft(directory, sha: "old").save(Data([1]), page: 1)
        try draft(directory, sha: "old", origin: other).save(Data([2]), page: 1)
        let files = try #require(FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil))
        for case let file as URL in files where file.pathExtension == "ink" {
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: -31 * 24 * 3600)],
                                                  ofItemAtPath: file.path)
        }
        // Inspect the folders directly so reopening cannot prune on behalf of the startup sweep.
        let first = try FileManager.default.contentsOfDirectory(at: marks(directory), includingPropertiesForKeys: nil)
        let second = try FileManager.default.contentsOfDirectory(at: marks(directory, origin: other),
                                                                includingPropertiesForKeys: nil)
        let recent = try #require(first.first).deletingLastPathComponent().appending(path: "recent")
        try LocalFiles.write(Data([3]), to: recent.appending(path: "1.ink"))
        MarkDraft.pruneAll(directory: directory)
        #expect(first.count == 1)
        #expect(second.count == 1)
        for folder in first + second { #expect(!FileManager.default.fileExists(atPath: folder.path)) }
        #expect(try Data(contentsOf: recent.appending(path: "1.ink")) == Data([3]))
    }

    @Test func pruningKeepsAFolderWhoseAgeCannotBeRead() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory).save(Data([1]), page: 1)
        let all = try marks(directory)
        let folder = try #require(FileManager.default.contentsOfDirectory(at: all, includingPropertiesForKeys: nil).first)
        let empty = all.appending(path: "empty")
        let manager = FileManager.default
        try manager.createDirectory(at: empty, withIntermediateDirectories: false)
        try manager.setAttributes([.posixPermissions: 0o000], ofItemAtPath: folder.path)
        defer { try? manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path) }
        #expect(throws: CocoaError.self) { try manager.contentsOfDirectory(atPath: folder.path) }
        MarkDraft.pruneAll(directory: directory)
        #expect(manager.fileExists(atPath: folder.path))
        #expect(!manager.fileExists(atPath: empty.path))
    }

    @Test func aFileInTheFolderIsNamedAsTheServerReadsIt() {
        #expect(APIClient.instanceFileURL("example", path: "out/a+b & c.pdf")
                == "/app/v1/file/instance/example?path=out/a%2Bb%20%26%20c.pdf")
    }

    @Test func aLargeSheetStaysUnderThePixelLimit() {
        #expect(MarkedPDF.scale(width: 595, height: 842) == 3)
        #expect(MarkedPDF.scale(width: 2384, height: 3370) * 3370 <= 4096)
    }

    /// A signature on a page stored turned was sent as an empty picture: its ink was left in the unturned page's space.
    @Test(arguments: [(0, 100.0, 700.0), (90, 142.0, 100.0), (180, 495.0, 142.0), (270, 700.0, 495.0), (-90, 700.0, 495.0)])
    func inkOnATurnedPageGoesWhereItIsSeen(turned: Int, x: Double, y: Double) {
        let page = MarkedPDF.shown(width: 595, height: 842, turned: turned)
        #expect(CGPoint(x: 100, y: 700).applying(page.turn) == CGPoint(x: x, y: y))
        #expect(page.size == (turned % 180 == 0 ? CGSize(width: 595, height: 842) : CGSize(width: 842, height: 595)))
        #expect(CGRect(x: 0, y: 0, width: 595, height: 842).applying(page.turn) == CGRect(origin: .zero, size: page.size))
    }
}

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

    private func draft(_ directory: URL, sha: String = "aa", cid: String? = "c1") throws -> MarkDraft {
        try MarkDraft(origin: origin, instance: "example", cid: cid, sha256: sha, directory: directory)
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
    @Test func oldInkIsRemoved() throws {
        let directory = try scratch()
        defer { try? FileManager.default.removeItem(at: directory) }
        try draft(directory, sha: "old").save(Data([1]), page: 1)
        let files = try #require(FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil))
        for case let file as URL in files where file.pathExtension == "ink" {
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: -31 * 24 * 3600)],
                                                  ofItemAtPath: file.path)
        }
        try draft(directory, sha: "new").save(Data([2]), page: 1)
        #expect(try draft(directory, sha: "old").load().isEmpty)
        #expect(try draft(directory, sha: "new").load() == [1: Data([2])])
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

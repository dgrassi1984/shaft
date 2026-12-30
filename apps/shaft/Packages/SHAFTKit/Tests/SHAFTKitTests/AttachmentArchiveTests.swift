import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

struct AttachmentArchiveTests {
    private let title = "tundra 2026-12-30 14.33"

    @Test func namesAreSafeAndDistinct() {
        let input = [
            "tundra.txt", "TUNDRA.txt", "tundra 2.txt", "tundra.txt", "café.txt", "cafe\u{301}.txt",
            "../tundra.txt", "/tundra.txt", "C:\\tundra.txt", "a\u{0}\t\nb\u{202E}\u{200D}.txt",
            " ", ".", " .. ", "  tundra.pdf  ",
        ]
        let actual = AttachmentArchive.names(input)
        #expect(actual == [
            "tundra.txt", "TUNDRA 3.txt", "tundra 2.txt", "tundra 4.txt", "café.txt", "café 2.txt",
            ".._tundra.txt", "_tundra.txt", "C__tundra.txt", "a___b__.txt",
            "file", "file 2", "file 3", "tundra.pdf",
        ])
        #expect(Array(actual[5].utf8) == Array("café 2.txt".utf8))
    }

    @Test func longNamesKeepTheirExtensionAndWholeCharacters() {
        let letter = "👍🏽"
        let long = String(repeating: letter, count: 40) + ".txt"
        let names = AttachmentArchive.names([long, long, "a." + String(repeating: "x", count: 300)])
        #expect(names[0] == String(repeating: letter, count: 31) + ".txt")
        #expect(names[1] == String(repeating: letter, count: 31) + " 2.txt")
        #expect(names[2].hasPrefix("a."))
        #expect(names.allSatisfy { $0.utf8.count <= 255 })
    }

    @Test func titleUsesTheSuppliedTimeZoneAndIsSafe() throws {
        let date = try #require(ISO8601DateFormatter().date(from: "2026-12-30T13:33:00Z"))
        let zone = try #require(TimeZone(secondsFromGMT: 3600))
        #expect(AttachmentArchive.title(instance: "tundra", at: date, timeZone: zone) == title)
        #expect(AttachmentArchive.title(instance: "/tundra", at: date, timeZone: zone) == "_" + title)
    }

    #if os(macOS)
    @Test func zipContainsBothSameNamedFilesAfterTheWorkingFolderIsRemoved() async throws {
        let server = StubServer { .data(Data($0.path.utf8)) }
        let progress = Mutex<[Int]>([])
        let archive = try await withBase { base in
            try await AttachmentArchive.make([file(0), file(1)], title: title, client: server.client, base: base) { done in
                progress.withLock { $0.append(done) }
            }
        }
        #expect(archive.name == title + ".zip")
        #expect(archive.missing.isEmpty)
        #expect(progress.withLock { $0 } == [1, 2])
        #expect(server.requests.map(\.path) == ["/file/0", "/file/1"])
        #expect(try extract(archive) == [title + "/tundra.txt": Data("/file/0".utf8),
                                      title + "/tundra 2.txt": Data("/file/1".utf8)])
    }
    #endif

    @Test func aRefusedFileIsReportedAndTheRestStillDownload() async throws {
        let server = StubServer { request in
            request.path == "/file/1" ? Self.refused(404, "Gone.") : .data(Data(request.path.utf8))
        }
        let archive = try await withBase { base in
            try await AttachmentArchive.make([file(0), file(1, name: "missing.txt"), file(2)],
                                             title: title, client: server.client, base: base) { _ in }
        }
        #expect(archive.missing.map(\.name) == ["missing.txt"])
        #expect(archive.missing.map(\.message) == ["Gone."])
        #expect(server.requests.map(\.path) == ["/file/0", "/file/1", "/file/2"])
        #if os(macOS)
        #expect(try extract(archive) == [title + "/tundra.txt": Data("/file/0".utf8),
                                      title + "/tundra 2.txt": Data("/file/2".utf8)])
        #endif
    }

    @Test func allRefusedThrowsWithBothNames() async throws {
        let server = StubServer { _ in Self.refused(404, "Gone.") }
        try await withBase { base in
            do {
                _ = try await AttachmentArchive.make([file(0), file(1)], title: title, client: server.client, base: base) { _ in }
                Issue.record("Expected an all-refused error")
            } catch let error as AttachmentArchive.AllRefused {
                #expect(error.localizedDescription.contains("tundra.txt"))
                #expect(error.localizedDescription.contains("tundra 2.txt"))
            }
        }
        #expect(server.requests.count == 2)
    }

    @Test func aTransportFailureAbortsTheDownload() async throws {
        let server = StubServer { request in
            if request.path == "/file/1" { throw URLError(.notConnectedToInternet) }
            return .data(Data(request.path.utf8))
        }
        try await withBase { base in
            do {
                _ = try await AttachmentArchive.make([file(0), file(1), file(2)],
                                                     title: title, client: server.client, base: base) { _ in }
                Issue.record("Expected a transport error")
            } catch APIError.transport(let code, _) {
                #expect(code == URLError.Code.notConnectedToInternet.rawValue)
            }
        }
        #expect(server.requests.map(\.path) == ["/file/0", "/file/1"])
    }

    @Test func anUnauthorizedResponseAbortsTheDownload() async throws {
        let server = StubServer { request in
            request.path == "/file/1" ? Self.refused(401, "Pair again.") : .data(Data(request.path.utf8))
        }
        try await withBase { base in
            do {
                _ = try await AttachmentArchive.make([file(0), file(1), file(2)],
                                                     title: title, client: server.client, base: base) { _ in }
                Issue.record("Expected an authorization error")
            } catch let error as APIError {
                #expect(error.status == 401)
                #expect(error.message == "Pair again.")
            }
        }
        #expect(server.requests.map(\.path) == ["/file/0", "/file/1"])
    }

    @Test func cancellationBetweenFilesRemovesTheWorkingFolder() async throws {
        let server = StubServer { .data(Data($0.path.utf8)) }
        try await withBase { base in
            let task = Task {
                try await AttachmentArchive.make([file(0), file(1)], title: title, client: server.client, base: base) { _ in
                    withUnsafeCurrentTask { $0?.cancel() }
                }
            }
            await #expect(throws: CancellationError.self) { try await task.value }
        }
        #expect(server.requests.map(\.path) == ["/file/0"])
    }

    private func file(_ index: Int, name: String = "tundra.txt") -> SHAFTKit.Attachment {
        SHAFTKit.Attachment(name: name, bytes: 7, image: false, text: true, url: "/file/\(index)")
    }

    private static func refused(_ status: Int, _ message: String) -> StubServer.Response {
        .json(status, #"{"error":{"code":"refused_file","message":"\#(message)"}}"#)
    }

    private func withBase<T>(_ body: (URL) async throws -> T) async throws -> T {
        let files = FileManager.default
        let base = files.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try files.createDirectory(at: base, withIntermediateDirectories: false)
        defer {
            #expect((try? files.contentsOfDirectory(atPath: base.path)) == [])
            try? files.removeItem(at: base)
        }
        return try await body(base)
    }

    #if os(macOS)
    private func extract(_ archive: AttachmentArchive.Archive) throws -> [String: Data] {
        let files = FileManager.default
        let root = files.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try files.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? files.removeItem(at: root) }
        let zip = root.appending(path: archive.name)
        let extracted = root.appending(path: "extracted", directoryHint: .isDirectory)
        try archive.data.write(to: zip)
        let ditto = Process()
        ditto.executableURL = URL(filePath: "/usr/bin/ditto")
        ditto.arguments = ["-x", "-k", zip.path, extracted.path]
        try ditto.run()
        ditto.waitUntilExit()
        try #require(ditto.terminationStatus == 0)
        // Whole paths: an entry outside the zip's one folder must not pass for the file it is named after.
        #expect(try files.contentsOfDirectory(atPath: root.path).sorted() == ["extracted", archive.name].sorted())
        var contents: [String: Data] = [:]
        for path in try files.subpathsOfDirectory(atPath: extracted.path) where path != title {
            contents[path] = try Data(contentsOf: extracted.appending(path: path))
        }
        return contents
    }
    #endif
}

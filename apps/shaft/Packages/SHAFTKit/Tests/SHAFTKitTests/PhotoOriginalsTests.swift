import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct PhotoOriginalsTests {
    private let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
    private let body = Data("original JPEG bytes".utf8)
    private let start = Date(timeIntervalSince1970: 1_800_000_000)

    static func queue(in folder: URL) -> PhotoOriginals {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        return PhotoOriginals(configuration: configuration, folder: folder)
    }

    private var queueFolder: URL { folder.appending(path: "queue") }

    private var files: [URL] {
        (try? FileManager.default.contentsOfDirectory(at: queueFolder, includingPropertiesForKeys: nil)) ?? []
    }

    private func enqueue(_ queue: PhotoOriginals, client: APIClient) throws {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appending(path: "staged.jpg")
        try body.write(to: file)
        queue.resume(client: client)
        queue.enqueue(file, client: client, instance: "example", mid: "original+id", index: 1)
    }

    @Test(arguments: [400, 404, 409, 413])
    func refusedUploadsAreDropped(status: Int) async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(status, "{}") }
        let queue = Self.queue(in: queueFolder)
        try enqueue(queue, client: server.client)

        try #require(await eventually(within: .seconds(5)) { server.requests.count == 1 && files.isEmpty })
        let request = try #require(server.requests.first)
        #expect(request.method == "PUT")
        #expect(request.path == "/app/v1/chat/example/photo-original")
        #expect(request.query("mid") == "original+id")
        #expect(request.query("j") == "1")
        #expect(request.header("Authorization") == server.credential.bearer)
        #expect(request.header("Accept") == "application/json")
        #expect(request.header("Content-Type") == "image/jpeg")
        #expect(request.body == body)
    }

    private func refusedForNow(_ server: StubServer) async throws -> PhotoOriginals {
        let queue = Self.queue(in: queueFolder)
        queue.now = { start }
        try enqueue(queue, client: server.client)
        try #require(await eventually(within: .seconds(5)) {
            guard let sidecar = files.first(where: { $0.pathExtension == "json" }),
                  let data = try? Data(contentsOf: sidecar),
                  let fields = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return false }
            return fields["retryAt"] != nil
        })
        #expect(files.count == 2)
        #expect(server.requests.count == 1)
        return queue
    }

    @Test(arguments: [false, true])
    func retryKeepsTheOriginalAndWorksAfterRelaunch(relaunch: Bool) async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(503, "{}") }
        let first = try await refusedForNow(server)
        server.setAnswer { _ in .json(200, "{}") }
        let resumed = relaunch ? Self.queue(in: queueFolder) : first
        resumed.now = { start.addingTimeInterval(61) }
        resumed.resume(client: server.client)
        try #require(await eventually(within: .seconds(5)) { server.requests.count == 2 && files.isEmpty })
        #expect(server.requests.last?.body == body)
    }

    /// Each try sends the whole photo again: a flat minute between tries would spend the battery on a server that is down.
    @Test func laterRetriesWaitLonger() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(503, "{}") }
        let queue = try await refusedForNow(server)
        queue.now = { start.addingTimeInterval(61) }
        queue.resume(client: server.client)
        try #require(await eventually(within: .seconds(5)) {
            guard let sidecar = files.first(where: { $0.pathExtension == "json" }),
                  let data = try? Data(contentsOf: sidecar),
                  let fields = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let retryAt = fields["retryAt"] as? Double else { return false }
            return retryAt == start.addingTimeInterval(61 + 120).timeIntervalSinceReferenceDate
        })
        #expect(server.requests.count == 2)
    }

    @Test(arguments: [false, true])
    func expiredAndOtherPairingsLeftoversAreDropped(expired: Bool) async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(503, "{}") }
        _ = try await refusedForNow(server)
        var credential = server.credential
        if !expired { credential.secret = "different-pairing" }

        let resumed = Self.queue(in: queueFolder)
        resumed.now = { start.addingTimeInterval(expired ? 3 * 24 * 60 * 60 + 1 : 61) }
        resumed.resume(client: APIClient(credential: credential, session: server.session))
        try #require(await eventually(within: .seconds(5)) { files.isEmpty })
        #expect(server.requests.count == 1)
    }
}

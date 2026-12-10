import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

/// The chunks' way through the system's URL session. An ephemeral session stands in for the background one, which needs
/// an app: what differs (the system going on without the app) is checked in the simulator (apps/shaft/README.md).
@MainActor
struct MeetingTransferTests {
    nonisolated private static let detail = "/app/v1/meetings/m-example"
    private let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)

    private func transfer(directTime: Duration = .zero) -> MeetingTransfer {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        return MeetingTransfer(configuration: configuration, folder: folder.appending(path: "chunks"), directTime: directTime)
    }

    private func recording() throws -> URL {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let audio = folder.appending(path: "meeting.caf")
        try Data("abcdefghij".utf8).write(to: audio)
        return audio
    }

    private let create = MeetingCreate(title: "", mode: "inperson", started: Date(timeIntervalSince1970: 0),
                                       device: "example", ext: "caf")

    nonisolated private static func answer(_ request: StubServer.Request) -> StubServer.Response {
        switch (request.method, request.path) {
        case ("POST", "/app/v1/meetings"): .json(201, #"{"id":"m-example","chunk_size":4,"received":[]}"#)
        case ("GET", "\(detail)/upload"): .json(200, #"{"chunk_size":4,"received":[]}"#)
        case ("PUT", _): .json(200, #"{"received":[0]}"#)
        case ("POST", "\(detail)/finish"): .json(200, """
            {"id":"m-example","title":"Meeting","created":"2026-11-25T14:02:31Z","started":"2026-11-25T14:02:31Z",
             "mode":"inperson","device":"example","ext":"caf","state":"queued","chunk_size":4,"chunks_received":[0,1,2]}
            """)
        default: .json(400, #"{"error":{"code":"bad_request","message":"Unexpected request."}}"#)
        }
    }

    private func sent(_ server: StubServer) -> [Int: [String]] {
        Dictionary(grouping: server.requests.filter { $0.method == "PUT" }) { Int($0.path.split(separator: "/").last!)! }
            .mapValues { $0.map { String(decoding: $0.body, as: UTF8.self) } }
    }

    private func chunkFiles() -> [String] {
        (try? FileManager.default.contentsOfDirectory(atPath: folder.appending(path: "chunks").path)) ?? []
    }

    @Test(arguments: [true, false])
    func everyChunkGoesThroughTheSystemSessionOnce(active: Bool) async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { Self.answer($0) }
        let transfer = transfer()
        transfer.active = active
        transfer.passStarted()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        await uploader.upload(create)

        #expect(uploader.state == .done("m-example"))
        #expect(uploader.bytesSent == 10)
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh"], 2: ["ij"]])
        #expect(server.requests.filter { $0.method == "PUT" }.allSatisfy { $0.header("Authorization") != nil })
        #expect(chunkFiles().isEmpty)
    }

    /// From the background the app sends by itself first: what it queues there the system may put off for hours.
    @Test func fromTheBackgroundTheAppSendsUntilItsTimeIsUp() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { request in
            var response = Self.answer(request)
            // The app's own second chunk hangs; the system's goes through.
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                response.beforeReply = { try? await Task.sleep(for: .seconds(60)) }
            }
            return response
        }
        let transfer = transfer(directTime: .seconds(3))
        transfer.passStarted()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        let began = ContinuousClock.now
        await uploader.upload(create)

        #expect(uploader.state == .done("m-example"))
        #expect(ContinuousClock.now - began < .seconds(30))
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh", "efgh"], 2: ["ij"]])
    }

    @Test func aRefusedChunkFailsAndALostOneIsSentAgain() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { request in
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                throw StubServer.NetworkDown()
            }
            return Self.answer(request)
        }
        let transfer = transfer()
        transfer.active = true
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        await uploader.upload(create)
        #expect(uploader.state == .done("m-example"))
        #expect(sent(server)[1]?.count == 2)

        let refusing = StubServer { request in
            request.method == "PUT" ? .json(409, #"{"error":{"code":"conflict","message":"No longer uploading."}}"#)
                : Self.answer(request)
        }
        try FileManager.default.removeItem(at: audio.appendingPathExtension(MeetingUploader.recordExtension))
        let refused = MeetingUploader(client: refusing.client, audioURL: audio, transfer: transfer)
        await refused.upload(create)
        #expect(refused.state == .failed("No longer uploading."))
    }

    /// A cancelled pass leaves its chunks on their way, and the next one waits for them instead of sending them twice.
    @Test func theNextPassWaitsForChunksStillOnTheirWay() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { request in
            var response = Self.answer(request)
            if request.method == "PUT" { response.beforeReply = { try? await Task.sleep(for: .milliseconds(500)) } }
            return response
        }
        let transfer = transfer()
        transfer.active = true
        let client = server.client
        let first = MeetingUploader(client: client, audioURL: audio, transfer: transfer)
        let pass = Task { await first.upload(create) }
        let deadline = ContinuousClock.now + .seconds(3)
        while sent(server).count < 3, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        pass.cancel()
        await pass.value
        #expect(first.state == .idle)

        let next = MeetingUploader(client: client, audioURL: audio, transfer: transfer)
        await next.upload(create)
        #expect(next.state == .done("m-example"))
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh"], 2: ["ij"]])
    }

    /// What was queued from the background is queued again, to go at once, when the app is back on screen.
    @Test func comingBackOnScreenSendsDeferredChunksNow() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { request in
            var response = Self.answer(request)
            // The deferred one never gets through.
            if request.path.hasSuffix("/chunk/2"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                response.beforeReply = { try? await Task.sleep(for: .seconds(30)) }
            }
            return response
        }
        let transfer = transfer()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        let pass = Task { await uploader.upload(create) }
        let deadline = ContinuousClock.now + .seconds(3)
        while sent(server)[2] == nil, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        transfer.active = true
        await transfer.reconcile(with: server.client)
        await pass.value
        #expect(uploader.state == .done("m-example"))
        #expect(sent(server)[2] == ["ij", "ij"])
        #expect(chunkFiles().isEmpty)
    }

    /// A pairing forgotten while iOS still held its chunks: they are not sent again with the old credential.
    @Test func anotherPairingStopsWhatWasOnItsWay() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { request in
            var response = Self.answer(request)
            if request.method == "PUT" { response.beforeReply = { try? await Task.sleep(for: .seconds(30)) } }
            return response
        }
        let transfer = transfer()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        let pass = Task { await uploader.upload(create) }
        let deadline = ContinuousClock.now + .seconds(3)
        while sent(server).count < 3, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        pass.cancel()
        await pass.value
        transfer.active = true
        await transfer.reconcile(with: StubServer { Self.answer($0) }.client)
        let emptied = ContinuousClock.now + .seconds(3)
        while !chunkFiles().isEmpty, ContinuousClock.now < emptied { try await Task.sleep(for: .milliseconds(5)) }
        #expect(chunkFiles().isEmpty)
        #expect(server.requests.filter { $0.method == "PUT" }.count == 3)
    }

    @Test func theSameAudioIsTheSameMeeting() {
        let hash = "72399361da6a7754fec986dca5b7cbaf1c810a28ded4abaf56b2106d06cb78b0"
        #expect(MeetingUploader.clientId(for: hash)?.uuidString == "72399361-DA6A-7754-FEC9-86DCA5B7CBAF")
    }

    /// Hosts whose one misbehaving answer was given.
    nonisolated private static let hung = Mutex<Set<String>>([])
}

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
    func everyChunkIsSentOnce(active: Bool) async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let server = StubServer { Self.answer($0) }
        let transfer = transfer()
        transfer.active = active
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
        let held = MeetingReplyGate()
        let queued = MeetingReplyGate()
        defer { Task { await held.release(); await queued.release() } }
        let server = StubServer { request in
            var response = Self.answer(request)
            // Hold the app's own second chunk and the system's remaining chunks separately.
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                response.beforeReply = { await held.wait() }
            } else if request.path.hasSuffix("/chunk/1") || request.path.hasSuffix("/chunk/2") {
                response.beforeReply = { await queued.wait() }
            }
            return response
        }
        let transfer = transfer(directTime: .seconds(3))
        let clock = MeetingDirectClock()
        transfer.directNow = { clock.now }
        transfer.passStarted()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        uploader.waitForDirectTimeout = { _ in try await clock.waitForExpiry() }
        let pass = Task { await uploader.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { sent(server)[1] != nil })
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh"]])
        // Expire the direct budget while the second chunk's answer is still held.
        clock.expire()
        // The system must own both remaining chunks before the app's stalled request is answered.
        try #require(await eventually { transfer.waitingChunks == [1, 2] })
        await queued.release()
        try #require(await eventually { uploader.state == .done("m-example") })
        await pass.value

        #expect(uploader.state == .done("m-example"))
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
        let held = MeetingReplyGate()
        defer { Task { await held.release() } }
        let server = StubServer { request in
            var response = Self.answer(request)
            if request.method == "PUT" { response.beforeReply = { await held.wait() } }
            return response
        }
        let transfer = transfer()
        let client = server.client
        let first = MeetingUploader(client: client, audioURL: audio, transfer: transfer)
        let pass = Task { await first.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { sent(server).count == 3 })
        pass.cancel()
        await pass.value
        #expect(first.state == .idle)

        let next = MeetingUploader(client: client, audioURL: audio, transfer: transfer)
        let resumed = Task { await next.upload(create) }
        defer { resumed.cancel() }
        try #require(await eventually { transfer.waitingChunks == [0, 1, 2] })
        await held.release()
        await resumed.value
        #expect(next.state == .done("m-example"))
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh"], 2: ["ij"]])
    }

    /// 2026-12-22: with SHAFT on screen the chunks were the system's to send. One whose connection had died waited there
    /// for a minute to half an hour, and the bar stood still at 14 chunks of 15 with nothing on its way.
    @Test func onScreenTheAppSendsAndLeavingItTheSystemTakesTheRest() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let held = MeetingReplyGate()
        let queued = MeetingReplyGate()
        defer { Task { await held.release(); await queued.release() } }
        let server = StubServer { request in
            var response = Self.answer(request)
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                response.beforeReply = { await held.wait() }
            } else if request.path.hasSuffix("/chunk/1") || request.path.hasSuffix("/chunk/2") {
                response.beforeReply = { await queued.wait() }
            }
            return response
        }
        let transfer = transfer(directTime: .seconds(3))
        let clock = MeetingDirectClock()
        transfer.directNow = { clock.now }
        transfer.active = true
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        uploader.waitForDirectTimeout = { _ in try await Task.sleep(for: .milliseconds(5)) }
        let pass = Task { await uploader.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { sent(server)[1] != nil })
        #expect(sent(server) == [0: ["abcd"], 1: ["efgh"]])
        #expect(!transfer.waitsForSystem)
        #expect(chunkFiles().isEmpty)
        #expect(uploader.state == .uploading(0.4))

        transfer.active = false
        #expect(transfer.sendsDirectly)
        clock.expire()
        try #require(await eventually { transfer.waitingChunks == [1, 2] })
        await queued.release()
        await pass.value
        #expect(uploader.state == .done("m-example"))
    }

    /// A bar that stands still says why: the server does not answer.
    @Test func anUploadThatGetsNoAnswerSaysSo() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let held = MeetingReplyGate()
        defer { Task { await held.release() } }
        let server = StubServer { request in
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                throw StubServer.NetworkDown()
            }
            var response = Self.answer(request)
            if request.path.hasSuffix("/chunk/2") { response.beforeReply = { await held.wait() } }
            return response
        }
        let transfer = transfer()
        transfer.active = true
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        let pass = Task { await uploader.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { uploader.waiting })
        #expect(uploader.state == .uploading(0.4))
        try #require(await eventually { uploader.state == .uploading(0.8) })
        #expect(!uploader.waiting)
        await held.release()
        await pass.value
        #expect(uploader.state == .done("m-example"))
    }

    /// The app's try failed and the system took the chunk over: once one gets through, nothing is interrupted any more.
    @Test func aChunkTheSystemGetsThroughEndsTheInterruption() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let held = MeetingReplyGate()
        defer { Task { await held.release() } }
        let server = StubServer { request in
            if request.path.hasSuffix("/chunk/1"), Self.hung.withLock({ $0.insert(request.url.host() ?? "").inserted }) {
                throw StubServer.NetworkDown()
            }
            var response = Self.answer(request)
            if request.path.hasSuffix("/chunk/2") { response.beforeReply = { await held.wait() } }
            return response
        }
        let transfer = transfer(directTime: .seconds(3))
        let clock = MeetingDirectClock()
        transfer.directNow = { clock.now }
        transfer.passStarted()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        uploader.waitForDirectTimeout = { _ in try await clock.waitForExpiry() }
        let pass = Task { await uploader.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { uploader.waiting })
        clock.expire()
        try #require(await eventually { uploader.state == .uploading(0.8) })
        #expect(transfer.waitsForSystem)
        #expect(!uploader.waiting)
        await held.release()
        await pass.value
        #expect(uploader.state == .done("m-example"))
    }

    /// A pairing forgotten while iOS still held its chunks: they are not sent again with the old credential.
    @Test func anotherPairingStopsWhatWasOnItsWay() async throws {
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = try recording()
        let held = MeetingReplyGate()
        defer { Task { await held.release() } }
        let server = StubServer { request in
            var response = Self.answer(request)
            if request.method == "PUT" { response.beforeReply = { await held.wait() } }
            return response
        }
        let transfer = transfer()
        let uploader = MeetingUploader(client: server.client, audioURL: audio, transfer: transfer)
        let pass = Task { await uploader.upload(create) }
        defer { pass.cancel() }
        try #require(await eventually { sent(server).count == 3 })
        pass.cancel()
        await pass.value
        let other = StubServer { Self.answer($0) }
        try FileManager.default.removeItem(at: audio.appendingPathExtension(MeetingUploader.recordExtension))
        let next = MeetingUploader(client: other.client, audioURL: audio, transfer: transfer)
        await next.upload(create)
        #expect(next.state == .done("m-example"))
        #expect(sent(other) == [0: ["abcd"], 1: ["efgh"], 2: ["ij"]])
        #expect(await eventually { chunkFiles().isEmpty })
        #expect(server.requests.filter { $0.method == "PUT" }.count == 3)
    }

    @Test func theSameAudioIsTheSameMeeting() {
        let hash = "72399361da6a7754fec986dca5b7cbaf1c810a28ded4abaf56b2106d06cb78b0"
        #expect(MeetingUploader.clientId(for: hash)?.uuidString == "72399361-DA6A-7754-FEC9-86DCA5B7CBAF")
    }

    /// Hosts whose one misbehaving answer was given.
    nonisolated private static let hung = Mutex<Set<String>>([])
}

/// This holds an answer until the test has cancelled, reconciled, or attached to the existing tasks.
private actor MeetingReplyGate {
    private var released = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        if released { return }
        await withCheckedContinuation { waiters.append($0) }
    }

    func release() {
        released = true
        for waiter in waiters { waiter.resume() }
        waiters.removeAll()
    }
}

/// The three-second budget expires only when the test advances it.
private final class MeetingDirectClock: Sendable {
    private let start = ContinuousClock.now
    private let expired = Mutex(false)

    var now: ContinuousClock.Instant {
        expired.withLock { $0 ? start + .seconds(3) : start }
    }

    func expire() { expired.withLock { $0 = true } }

    func waitForExpiry() async throws {
        while !expired.withLock({ $0 }) { try await Task.sleep(for: .milliseconds(5)) }
        try Task.checkCancellation()
    }
}

#if os(macOS)
import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct MacCommandHostTests {
    private typealias Fixture = MacCommandTestData
    private enum Declined: Error { case no }

    private func withHost(
        store: MemoryMacCommandStore,
        runner: any MacCommandRunning = Runner(),
        serverHere: Bool = false,
        confirm: @escaping @MainActor (String) async throws -> Void = { _ in },
        _ test: @MainActor (MacCommandHost) async throws -> Void
    ) async throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString,
                                                                      directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: folder) }
        let host = MacCommandHost(configuration: .init(
            store: store, historyFile: folder.appending(path: "mac-commands.json"), runner: runner,
            isServerHere: { _ in serverHere }, machineHash: { String(repeating: "1", count: 64) },
            macName: { "Example Mac" }, confirm: confirm, sleep: { try await Task.sleep(for: $0) }
        ))
        defer { host.shutDown() }
        try await test(host)
    }

    @Test func offByDefaultAndConfirmationRefusalChangesNothing() async throws {
        let server = StubServer { _ in .json(500, "{}") }
        let store = MemoryMacCommandStore()
        try await withHost(store: store, confirm: { _ in throw Declined.no }) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { host.availability == .available })
            #expect(!host.isOn)
            await #expect(throws: Declined.self) { try await host.choose(.ask, for: Fixture.instance) }
            #expect(!host.isOn)
            #expect(server.requests.allSatisfy { $0.method == "GET" })
            #expect(try store.load() == nil)
        }
    }

    @Test func remoteConflictTurnsOffLocally() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"off","message":"Off"}}"#) }
        let store = MemoryMacCommandStore(Fixture.record(server.client))
        try await withHost(store: store) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) {
                !host.isOn && server.requests.contains { $0.path.hasSuffix("/work") }
            })
            let work = try #require(server.requests.first { $0.path.hasSuffix("/work") })
            #expect(work.timeout == 35)
            #expect(work.query("wait") == "25")
            #expect(work.query("nonce")?.count == 64)
            #expect(try store.load() == nil)
        }
    }

    @Test func serverGrantsOnlyNarrow() async throws {
        let told = Told()
        let server = StubServer { request in
            if request.path.hasSuffix("/grants") {
                told.set(request.json?["grants"] as? [String: String] ?? [:])
                return .json(200, #"{"id":"m-12345678","name":"Example Mac","grants":{"example":"ask","removed":"ask"}}"#)
            }
            guard told.grants == nil else { return .json(503, "{}") }
            return try Fixture.work(grants: ["example": "free", "removed": "ask", "unknown": "free"])
        }
        let store = MemoryMacCommandStore(Fixture.record(server.client, grants: ["example": .ask, "removed": .free]))
        try await withHost(store: store) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { 
                told.grants != nil && (try? store.load()?.pendingGrants) == false
            })
            // The server had more than this Mac allows: it is told, by the call that only narrows.
            #expect(told.grants == ["example": "ask", "removed": "ask"])
            #expect(host.grants == ["example": .ask, "removed": .ask])
            #expect(try store.load()?.grants == ["example": .ask, "removed": .ask])
            #expect(!server.requests.contains { $0.path.hasSuffix("/on") })
        }
    }

    /// Bug: the whole choice was sent again when one instance was added, so the name of an instance deleted meanwhile
    /// gave its permission to a new one of that name. The server needs to know what this Mac had.
    @Test func aChoiceSaysWhatItChanges() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/on") {
                return .json(200, #"{"id":"m-12345678","name":"Example Mac","grants":{"added":"ask","kept":"ask"}}"#)
            }
            return .json(503, "{}")     // no poll has told it yet
        }
        let store = MemoryMacCommandStore(Fixture.record(server.client, grants: ["kept": .ask, "deleted": .free]))
        try await withHost(store: store) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { host.isOn })
            try await host.choose(.ask, for: "added")
            let sent = try #require(server.requests.last { $0.path.hasSuffix("/on") })
            #expect(sent.json?["id"] as? String == "m-12345678")
            #expect(sent.json?["held"] as? [String: String] == ["kept": "ask", "deleted": "free"])
            #expect(host.grants == ["kept": .ask, "added": .ask])
        }
    }

    @Test func aServerWithoutCommandsIsSaidToBeOld() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        try await withHost(store: MemoryMacCommandStore()) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { host.availability == .oldServer })
            #expect(!host.isOn)
        }
    }

    @Test func localNarrowingSurvivesAFailedServerWrite() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/work") {
                return try Fixture.work(grants: ["example": "free", "other": "free"])
            }
            return .json(503, "{}")
        }
        let store = MemoryMacCommandStore(Fixture.record(server.client, grants: ["example": .free, "other": .free]))
        try await withHost(store: store, confirm: { _ in Issue.record("Narrowing asked for confirmation.") }) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { host.isConnected })
            await #expect(throws: APIError.self) { try await host.set(["example": .ask]) }
            #expect(host.grants == ["example": .ask])
            #expect(try store.load()?.grants == ["example": .ask])
            #expect(try store.load()?.pendingGrants == true)
        }
    }

    @Test func serverHereDeletesRecordWithoutPolling() async throws {
        let server = StubServer { _ in .json(500, "{}") }
        let store = MemoryMacCommandStore(Fixture.record(server.client))
        try await withHost(store: store, serverHere: true) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(2)) { host.availability == .serverIsHere })
            #expect(!host.isOn)
            #expect(try store.load() == nil)
            #expect(server.requests.isEmpty)
        }
    }

    @Test func replayIsNotRunAndOffEndsTheRunningCommand() async throws {
        let script = Replay()
        let server = StubServer { try script.answer($0) }
        let store = MemoryMacCommandStore(Fixture.record(server.client))
        let runner = MacCommandRunner()
        try await withHost(store: store, runner: runner) { host in
            host.observe(server.client)
            try #require(await eventually(within: .seconds(3)) { host.problem?.contains("poll") == true })
            #expect(host.running.count == 1)
            #expect(server.requests.filter { $0.path.hasSuffix("/answer") }.isEmpty)
            await host.turnOff()
            #expect(!host.isOn)
            try #require(await eventually(within: .seconds(3)) { host.running.isEmpty })
            #expect(host.runs.map(\.state) == [.stopped])
            #expect(host.runs.map(\.exit) == [137])
            #expect(server.requests.filter { $0.path.hasSuffix("/off") }.count == 1)
            let nonces = server.requests.compactMap { $0.query("nonce") }
            #expect(Set(nonces).count == nonces.count)
        }
    }

    @MainActor
    private final class Runner: MacCommandRunning {
        func start(_ request: MacCommandGate.Run) throws -> Task<MacCommandResult, any Error> {
            Issue.record("Unexpected command start.")
            throw Declined.no
        }

        func stop(_ id: String) {}
        func stop(instance: String) {}
        func shutDown() {}
        func waitUntilEnded() {}
        func process(of id: String) -> ProcessIdentity? { nil }
        func endLeftovers(_ shells: [ProcessIdentity]) {}
    }

    private final class Told: @unchecked Sendable {
        private let lock = NSLock()
        private var kept: [String: String]?
        var grants: [String: String]? { lock.withLock { kept } }
        func set(_ grants: [String: String]) { lock.withLock { kept = grants } }
    }

    private final class Replay: @unchecked Sendable {
        private let lock = NSLock()
        private var envelope: MacCommandWork.Envelope?

        func answer(_ request: StubServer.Request) throws -> StubServer.Response {
            guard request.path.hasSuffix("/work") else { return .json(200, #"{"ok":true}"#) }
            return try lock.withLock {
                if envelope == nil {
                    let nonce = try #require(request.query("nonce"))
                    envelope = try Fixture.run(nonce: nonce, changes: ["command": "exec /bin/sleep 20", "timeout": 15])
                }
                return try Fixture.work(grants: [Fixture.instance: "ask"], envelope: envelope)
            }
        }
    }
}
#endif

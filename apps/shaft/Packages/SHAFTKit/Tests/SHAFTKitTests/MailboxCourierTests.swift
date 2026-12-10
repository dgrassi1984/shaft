import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

/// An in-memory zone. New polls see saved records and a failed operation leaves its records intact.
private actor MemoryMailbox: MailboxTransport {
    enum Operation: Equatable {
        case put(MailboxItem.Kind)
        case delete(UUID)
    }

    private(set) var operations: [Operation] = []
    private var records: [UUID: MailboxEnvelope]
    private var writes: [UUID: Int] = [:]
    private var revision = 0
    private var failAnswer = false
    private var outage: MailboxUnavailable?

    init(_ records: [MailboxEnvelope] = []) {
        self.records = Dictionary(uniqueKeysWithValues: records.map { ($0.id, $0) })
    }

    func failNextAnswer() { failAnswer = true }
    func setOutage(_ outage: MailboxUnavailable?) { self.outage = outage }

    func put(_ item: MailboxEnvelope) throws {
        if failAnswer, item.kind == .answer {
            failAnswer = false
            throw MailboxUnavailable("The connection dropped.")
        }
        operations.append(.put(item.kind))
        guard records[item.id] == nil else { return }
        revision += 1
        writes[item.id] = revision
        records[item.id] = item
    }

    func changes(since token: Data?) throws -> MailboxChanges {
        if let outage { throw outage }
        let since = token.flatMap { Int(String(decoding: $0, as: UTF8.self)) } ?? -1
        let changed = records.values.filter { (writes[$0.id] ?? 0) > since }
        return MailboxChanges(items: changed.sorted { $0.created < $1.created },
                              token: Data(String(revision).utf8))
    }

    func delete(_ id: UUID) {
        operations.append(.delete(id))
        records[id] = nil
        writes[id] = nil
    }
}

@MainActor
struct MailboxCourierTests {
    private nonisolated static let key = try! MailboxKey(id: "01234567", bytes: Data(repeating: 1, count: 32))
    private static let now = Date(timeIntervalSince1970: 1_800_000_000)
    private static let request = WatchRequest.send(instance: "tundra", text: "What arrived?", mid: "watch-example")

    private nonisolated static var keyReply: StubServer.Response {
        .data(try! JSONEncoder().encode(key))
    }

    private func courier(_ transport: MemoryMailbox, _ server: StubServer) -> MailboxCourier {
        MailboxCourier(transport: transport, client: server.client, language: { _ in .en })
    }

    @Test func deskListsInstancesAndReadsLatest() async throws {
        let list = String(decoding: try DecodingTests.fixture("instances"), as: UTF8.self)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances": .json(200, list)
            case "/app/v1/chat/tundra/stream": .events(WatchTurnTests.stream("It's ready."))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        var answer: WatchAnswer?
        let push = await WatchDesk.handle(.instances, client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(push == nil)
        #expect(answer?.instances == ["wisp"])
        _ = await WatchDesk.handle(.latest(instance: "tundra"), client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(answer?.reply?.text == "It's ready.")
    }

    @Test func savesTheAnswerBeforeDeletingTheRequestAndReplaysTheSameMidAfterFailure() async throws {
        let delivered = Mutex(Set<String>())
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/mailbox/key": return Self.keyReply
            case "/app/v1/chat/tundra/send":
                let body = String(decoding: request.body, as: UTF8.self)
                let mid = body.components(separatedBy: "name=\"mid\"\r\n\r\n").last?
                    .components(separatedBy: "\r\n").first ?? ""
                delivered.withLock { _ = $0.insert(mid) }
                return .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#)
            case "/app/v1/chat/tundra/stream": return .events(WatchTurnTests.stream("A letter."))
            default: return .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let request = try MailboxCrypto.seal(.request(Self.request), with: Self.key, created: Self.now)
        let zone = MemoryMailbox([request])
        await zone.failNextAnswer()
        let first = courier(zone, server)
        #expect(await first.poll(now: { Self.now }) == 3)
        await first.waitForRequests()
        #expect(await zone.operations == [])
        #expect(first.state == .problem("The connection dropped."))
        let restarted = courier(zone, server)
        #expect(await restarted.poll(now: { Self.now }) == 3)
        await restarted.waitForRequests()
        #expect(await zone.operations == [.put(.answer), .delete(request.id)])
        #expect(server.requests.filter { $0.path == "/app/v1/chat/tundra/send" }.count == 2)
        #expect(delivered.withLock { $0 } == ["watch-example"])
        let changes = try await zone.changes(since: nil)
        let answer = try #require(changes.items.first)
        guard case .answer(let requestID, .pushed(let reply)) = try MailboxCrypto.open(answer, with: Self.key)
        else { Issue.record("Expected a sealed reply."); return }
        #expect(requestID == request.id)
        #expect(reply.text == "A letter.")
        #expect(reply.mid == "watch-example")
    }

    @Test func refusesAnOldRequestAndRemovesExpiredAndForeignItems() async throws {
        let server = StubServer { _ in Self.keyReply }
        let old = try MailboxCrypto.seal(.request(Self.request), with: Self.key,
                                         created: Self.now.addingTimeInterval(-3601))
        let expired = try MailboxCrypto.seal(.request(Self.request), with: Self.key,
                                             created: Self.now.addingTimeInterval(-8 * 24 * 3600))
        let foreignKey = try MailboxKey(id: "76543210", bytes: Data(repeating: 2, count: 32))
        let foreign = try MailboxCrypto.seal(.request(Self.request), with: foreignKey, created: Self.now)
        let zone = MemoryMailbox([old, expired, foreign])
        let courier = courier(zone, server)
        #expect(await courier.poll(now: { Self.now }) == 3)
        await courier.waitForRequests()
        #expect(server.requests.allSatisfy { $0.path == "/app/v1/mailbox/key" })
        #expect(await zone.operations == [.delete(expired.id), .delete(foreign.id), .put(.answer), .delete(old.id)])
        let changes = try await zone.changes(since: nil)
        let answer = try #require(changes.items.first)
        guard case .answer(let requestID, .immediate(let value)) = try MailboxCrypto.open(answer, with: Self.key)
        else { Issue.record("Expected a refusal."); return }
        #expect(requestID == old.id)
        #expect(value.error == "This Watch request is more than an hour old. Send it again if you still need it.")
    }

    @Test func backoffGrowsToFiveMinutesHonorsCloudRetryAndResetsAfterSuccess() async throws {
        let server = StubServer { _ in Self.keyReply }
        let zone = MemoryMailbox()
        let courier = courier(zone, server)
        await zone.setOutage(MailboxUnavailable("iCloud is busy."))
        for delay: TimeInterval in [15, 30, 60, 120, 240, 300, 300] {
            #expect(await courier.poll(now: { Self.now }) == delay)
        }
        #expect(courier.state == .problem("iCloud is busy."))
        await zone.setOutage(MailboxUnavailable("iCloud is busy.", retryAfter: 360))
        #expect(await courier.poll(now: { Self.now }) == 360)
        await zone.setOutage(nil)
        #expect(await courier.poll(now: { Self.now }) == 15)
        #expect(courier.state == .waiting)
        await zone.setOutage(MailboxUnavailable("iCloud is busy."))
        #expect(await courier.poll(now: { Self.now }) == 15)
    }

    @Test func matchesOnlyTheRequestsAnswerAndKeepsItsDeadlineAcrossLaunches() throws {
        let item = try MailboxCrypto.seal(.request(Self.request), with: Self.key, created: Self.now)
        let pending = WatchMailboxPending(envelope: item, request: Self.request)
        let restored = try JSONDecoder().decode(WatchMailboxPending.self, from: JSONEncoder().encode(pending))
        var reply = WatchReplyPayload(instance: "tundra", mid: "watch-example", text: "A letter.",
                                      spoken: [], language: "en-US", voice: nil)
        #expect(restored.pollUntil == Self.now.addingTimeInterval(120))
        #expect(restored.matches(.answer(requestID: item.id, .pushed(reply))))
        #expect(!restored.matches(.answer(requestID: UUID(), .pushed(reply))))
        reply.mid = "watch-older"
        #expect(!restored.matches(.answer(requestID: item.id, .pushed(reply))))
    }
}

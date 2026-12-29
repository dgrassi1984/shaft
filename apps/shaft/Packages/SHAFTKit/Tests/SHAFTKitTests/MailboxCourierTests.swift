import Foundation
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
        if failAnswer, item.kind == .answer || item.kind == .reply {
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

    private func newAnswerDirectory() -> URL {
        FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
    }

    private func courier(_ transport: MemoryMailbox, _ server: StubServer, directory: URL) -> MailboxCourier {
        MailboxCourier(transport: transport, client: server.client, language: { _ in .en },
                       answerDirectory: directory)
    }

    @Test func deskListsInstancesAndReadsMailboxLatest() async throws {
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
        _ = await WatchDesk.handle(.latest(instance: "tundra"), client: server.client, language: { _ in .en },
                                   mailboxKeyID: Self.key.id) { answer = $0 }
        #expect(answer?.reply?.text == "It's ready.")
    }

    @Test func failedAnswerPutAcrossCourierRestartNeverSendsTheTurnTwice() async throws {
        let directory = newAnswerDirectory()
        defer { try? FileManager.default.removeItem(at: directory) }
        let feed = try WatchTurnTests.runningFeed(mid: "watch-example")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/mailbox/key": return Self.keyReply
            case "/app/v1/chat/tundra/send":
                return .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#)
            case "/app/v1/chat/tundra/web-1": return .json(200, feed)
            case "/app/v1/chat/tundra/stream": return .events(WatchTurnTests.stream("A letter."))
            default: return .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let request = try MailboxCrypto.seal(.request(Self.request), with: Self.key, created: Self.now)
        let zone = MemoryMailbox([request])
        await zone.failNextAnswer()
        let first = courier(zone, server, directory: directory)
        #expect(await first.poll(now: { Self.now }) == 3)
        await first.waitForRequests()
        #expect(await zone.operations == [])
        #expect(first.state == .problem("The connection dropped."))
        let cache = directory.appending(path: request.id.uuidString + ".json")
        let cached = try Data(contentsOf: cache)
        #expect(cached.range(of: Data("A letter.".utf8)) == nil)
        let restarted = courier(zone, server, directory: directory)
        #expect(await restarted.poll(now: { Self.now }) == 3)
        await restarted.waitForRequests()
        #expect(await zone.operations == [.put(.reply), .delete(request.id)])
        let sends = server.requests.filter { $0.path == "/app/v1/chat/tundra/send" }
        #expect(sends.count == 1)
        let sent = try #require(sends.first)
        #expect(String(decoding: sent.body, as: UTF8.self).contains("name=\"mailbox_key_id\"\r\n\r\n01234567"))
        #expect(!FileManager.default.fileExists(atPath: cache.path))
        let changes = try await zone.changes(since: nil)
        let answer = try #require(changes.items.first)
        guard case .answer(let requestID, .pushed(let reply)) = try MailboxCrypto.open(answer, with: Self.key)
        else { Issue.record("Expected a sealed reply."); return }
        #expect(requestID == request.id)
        #expect(reply.text == "A letter.")
        #expect(reply.mid == "watch-example")
    }

    @Test func refusesAnOldRequestAndLeavesAnotherServersItemsUntilExpiry() async throws {
        let directory = newAnswerDirectory()
        defer { try? FileManager.default.removeItem(at: directory) }
        let server = StubServer { _ in Self.keyReply }
        let old = try MailboxCrypto.seal(.request(Self.request), with: Self.key,
                                         created: Self.now.addingTimeInterval(-3601))
        let foreignKey = try MailboxKey(id: "76543210", bytes: Data(repeating: 2, count: 32))
        let expired = try MailboxCrypto.seal(.request(Self.request), with: foreignKey,
                                             created: Self.now.addingTimeInterval(-8 * 24 * 3600))
        let foreign = try MailboxCrypto.seal(.request(Self.request), with: foreignKey, created: Self.now)
        let zone = MemoryMailbox([old, expired, foreign])
        let courier = courier(zone, server, directory: directory)
        #expect(await courier.poll(now: { Self.now }) == 3)
        await courier.waitForRequests()
        #expect(server.requests.allSatisfy { $0.path == "/app/v1/mailbox/key" })
        #expect(await zone.operations == [.delete(expired.id), .put(.answer), .delete(old.id)])
        let changes = try await zone.changes(since: nil)
        #expect(changes.items.contains(foreign))
        let answer = try #require(changes.items.first { $0.kind == .answer })
        guard case .answer(let requestID, .immediate(let value)) = try MailboxCrypto.open(answer, with: Self.key)
        else { Issue.record("Expected a refusal."); return }
        #expect(requestID == old.id)
        #expect(value.error == "This Watch request is more than an hour old. Send it again if you still need it.")
    }

    @Test func backoffGrowsToFiveMinutesHonorsCloudRetryAndResetsAfterSuccess() async throws {
        let server = StubServer { _ in Self.keyReply }
        let zone = MemoryMailbox()
        let courier = courier(zone, server, directory: newAnswerDirectory())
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

    @Test func anOffMailboxChecksTheServerAgainInFiveMinutes() async {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"off","message":"Off"}}"#) }
        let zone = MemoryMailbox()
        let courier = courier(zone, server, directory: newAnswerDirectory())
        #expect(await courier.poll(now: { Self.now }) == 300)
        #expect(courier.state == .off)
        #expect(server.requests.map(\.path) == ["/app/v1/mailbox/key"])
    }

    @Test func mailboxLatestTurnStillFollowsTheRunningReplyToItsEnd() async throws {
        let directory = newAnswerDirectory()
        defer { try? FileManager.default.removeItem(at: directory) }
        let feed = try WatchTurnTests.runningFeed(mid: "watch-example")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/mailbox/key": Self.keyReply
            case "/app/v1/chat/tundra/web-1": .json(200, feed)
            case "/app/v1/chat/tundra/stream": .events(WatchTurnTests.stream("Finished."))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let request = try MailboxCrypto.seal(.request(.latestTurn(instance: "tundra", mid: "watch-example", chat: "web-1")),
                                             with: Self.key, created: Self.now)
        let zone = MemoryMailbox([request])
        let courier = courier(zone, server, directory: directory)
        _ = await courier.poll(now: { Self.now })
        await courier.waitForRequests()
        let changes = try await zone.changes(since: nil)
        let envelope = try #require(changes.items.first)
        guard case .answer(let id, .immediate(let answer)) = try MailboxCrypto.open(envelope, with: Self.key)
        else { Issue.record("Expected a completed check answer."); return }
        #expect(id == request.id)
        #expect(answer.reply?.text == "Finished.")
        #expect(!answer.running)
        #expect(server.requests.contains { $0.path.hasSuffix("/stream") && $0.query("cid") == "web-1" })
    }

    @Test func watchMailboxDoesNotStopPollingWaitingTurnsAfterFifteenMinutes() throws {
        for request in [Self.request, .latestTurn(instance: "tundra", mid: "watch-example")] {
            let envelope = try MailboxCrypto.seal(.request(request), with: Self.key, created: Self.now)
            let entry = WatchMailboxPending(envelope: envelope, request: request)
            #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(119)) == 2)
            #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(120)) == 10)
            #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(899)) == 10)
            #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(900)) == 60)
            #expect(WatchMailboxPending.pollDeadline([entry], after: Self.now.addingTimeInterval(900))
                    == Self.now.addingTimeInterval(86_400))
            #expect(WatchMailboxPending.pollDeadline([entry], after: Self.now.addingTimeInterval(86_400)) == nil)
        }
        for request in [WatchRequest.instances, .latest(instance: "tundra")] {
            let envelope = try MailboxCrypto.seal(.request(request), with: Self.key, created: Self.now)
            let entry = WatchMailboxPending(envelope: envelope, request: request)
            #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(899)) == 10)
            #expect(WatchMailboxPending.pollDeadline([entry], after: Self.now.addingTimeInterval(899))
                    == Self.now.addingTimeInterval(900))
            #expect(WatchMailboxPending.pollDeadline([entry], after: Self.now.addingTimeInterval(900)) == nil)
        }
    }

    @Test func wristDownSlowsMailboxPollingUntilTheWatchNeedsAFastReply() throws {
        let envelope = try MailboxCrypto.seal(.request(Self.request), with: Self.key, created: Self.now)
        var entry = WatchMailboxPending(envelope: envelope, request: Self.request)
        #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(119), fast: false) == 15)
        #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(120), fast: false) == 60)
        #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(120), fast: true) == 10)
        entry.pollStarted = Self.now.addingTimeInterval(120)
        #expect(WatchMailboxPending.pollInterval([entry], after: Self.now.addingTimeInterval(120), fast: false) == 15)
    }

    @Test func watchQuitBeforePutResendsTheOriginalSealedEnvelopeAndDate() async throws {
        let original = try MailboxCrypto.seal(.request(Self.request), with: Self.key,
                                              created: Self.now.addingTimeInterval(-3601))
        let data = try JSONEncoder().encode(WatchMailboxPending(envelope: original, request: Self.request))
        #expect(data.range(of: Data("What arrived?".utf8)) == nil)

        var restored = try JSONDecoder().decode(WatchMailboxPending.self, from: data)
        restored.pollStarted = Self.now
        let zone = MemoryMailbox()
        try await restored.upload(using: zone)
        #expect(try await zone.changes(since: nil).items == [original])
        #expect(restored.envelope == nil)
        #expect(restored.pollUntil == Self.now.addingTimeInterval(86_400))
    }

    @Test func pendingCreatedDuringTheLastWaitExtendsThePollingDeadline() throws {
        let first = try MailboxCrypto.seal(.request(WatchRequest.instances), with: Self.key, created: Self.now)
        let secondTime = Self.now.addingTimeInterval(899)
        let second = try MailboxCrypto.seal(.request(WatchRequest.instances), with: Self.key, created: secondTime)
        let before = WatchMailboxPending(envelope: first, request: WatchRequest.instances)
        let added = WatchMailboxPending(envelope: second, request: WatchRequest.instances)
        let wake = Self.now.addingTimeInterval(900)
        #expect(WatchMailboxPending.pollDeadline([before], after: wake) == nil)
        #expect(WatchMailboxPending.pollDeadline([before, added], after: wake) == secondTime.addingTimeInterval(900))
    }

    @Test func watchStopsPollingAfterSignOutUntilTheNextActivation() {
        var signIn = WatchMailboxSignIn()
        signIn.record(MailboxUnavailable("Offline"))
        #expect(signIn.canPoll)
        signIn.record(MailboxUnavailable("Sign in to iCloud", requiresSignIn: true))
        #expect(!signIn.canPoll)
        signIn.record(MailboxUnavailable("Offline"))
        #expect(!signIn.canPoll)
        signIn.becameActive()
        #expect(signIn.canPoll)
    }

    @Test func matchesOnlyTheRequestsAnswerAndKeepsItsDeadlineAcrossLaunches() throws {
        let item = try MailboxCrypto.seal(.request(Self.request), with: Self.key, created: Self.now)
        let pending = WatchMailboxPending(envelope: item, request: Self.request)
        let restored = try JSONDecoder().decode(WatchMailboxPending.self, from: JSONEncoder().encode(pending))
        var reply = WatchReplyPayload(instance: "tundra", mid: "watch-example", text: "A letter.",
                                      spoken: [], language: "en-US", voice: nil)
        #expect(restored.pollUntil == Self.now.addingTimeInterval(86_400))
        #expect(restored.matches(.answer(requestID: item.id, .pushed(reply))))
        #expect(!restored.matches(.answer(requestID: UUID(), .pushed(reply))))
        reply.mid = "watch-older"
        #expect(!restored.matches(.answer(requestID: item.id, .pushed(reply))))
    }
}

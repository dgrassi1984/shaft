import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct ReceiptTests {
    nonisolated private static let at = Date(timeIntervalSince1970: 1_767_225_601.25)
    nonisolated private static let accepted = #"{"ok":true,"recorded":1}"#
    nonisolated private static let assistant = #"{"type":"assistant","key":"a1","k":1,"ts":"2026-01-01T00:00:00Z","content":"Hi","activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true}"#
    nonisolated private static let sent = #"{"type":"sent","key":"sexample.md","file":"example.md","ts":"2026-01-01T00:00:00Z","kind":"question","open":true,"read":false,"text":"Hi","attachments":[]}"#

    @Test func queuePersistsAndKeepsTheOriginalTime() throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appending(path: "receipts.json")
        let first = event(1)
        let queue = ReceiptQueue(file: file)
        queue.enqueue(first)
        let restored = ReceiptQueue(file: file)
        restored.enqueue(ReceiptEvent(instance: first.instance, target: first.target, state: first.state,
                                      at: first.at.addingTimeInterval(30)))
        let watch = event(1, source: .watch)
        let read = event(1, state: .read)
        restored.enqueue([watch, read])
        #expect(ReceiptQueue(file: file).events == [first, watch, read])
        restored.clear()
        #expect(!FileManager.default.fileExists(atPath: file.path))
    }

    @Test func queueKeepsReadsWithinItsLimit() throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = ReceiptQueue(file: folder.appending(path: "receipts.json"), limit: 2)
        let read = event(1, state: .read)
        let newer = event(3)
        queue.enqueue([read, event(2), newer])
        #expect(queue.events == [read, newer])
    }

    @Test func batchesContainAtMostOneHundredEventsForTheSameInstance() async throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = ReceiptQueue(file: folder.appending(path: "receipts.json"))
        let server = StubServer { _ in .json(200, Self.accepted) }
        queue.enqueue((0..<205).map { event($0) } + [event(0, instance: "other")])
        await send(queue, to: server)
        let requests = server.requests
        #expect(requests.map(\.path) == Array(repeating: "/app/v1/receipts/example", count: 3)
                + ["/app/v1/receipts/other"])
        #expect(requests.map { ($0.json?["events"] as? [[String: Any]])?.count ?? 0 } == [100, 100, 5, 1])
        #expect(queue.events.isEmpty)
    }

    @Test func networkFailureKeepsTheBatchAndARefusalDropsIt() async throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appending(path: "receipts.json")
        let queue = ReceiptQueue(file: file)
        let server = StubServer { _ in throw URLError(.notConnectedToInternet) }
        let pending = event(1)
        queue.enqueue(pending)
        await send(queue, to: server)
        #expect(ReceiptQueue(file: file).events == [pending])
        server.setAnswer { _ in .json(422, "{}") }
        await send(queue, to: server)
        #expect(server.requests.count == 2)
        #expect(ReceiptQueue(file: file).events.isEmpty)
    }

    /// The operator's read must outlive a lapsed pairing: it goes once the device is paired again.
    @Test(arguments: [401, 403, 408, 429])
    func aLapsedPairingKeepsTheRead(_ status: Int) async throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appending(path: "receipts.json")
        let queue = ReceiptQueue(file: file)
        let server = StubServer { _ in .json(status, "{}") }
        let read = event(1, state: .read)
        queue.enqueue(read)
        await send(queue, to: server)
        #expect(server.requests.count == 1)
        #expect(ReceiptQueue(file: file).events == [read])
    }

    /// A server without receipts, or an instance that is gone: only what was refused is dropped.
    @Test func aMissingRouteDropsWhatItRefused() async throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appending(path: "receipts.json")
        let queue = ReceiptQueue(file: file)
        let server = StubServer { request in
            if request.path.hasSuffix("/gone") { return .json(404, "{}") }
            throw URLError(.notConnectedToInternet)
        }
        let kept = event(1)
        queue.enqueue([event(1, instance: "gone"), kept])
        await send(queue, to: server)
        #expect(ReceiptQueue(file: file).events == [kept])
    }

    @Test(arguments: [assistant, sent])
    func feedReceiptIsOptionalAndHasTimeAndSource(_ json: String) throws {
        let decoder = SHAFTJSON.decoder()
        let old = try decoder.decode(FeedItem.self, from: Data(json.utf8))
        #expect(old.readReceipt == nil)

        var object = try #require(JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any])
        object["receipt"] = ["at": "2026-01-01T01:00:01.250000+01:00", "source": "watch"]
        let current = try decoder.decode(FeedItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(current.readReceipt?.at == Self.at)
        #expect(current.readReceipt?.source == "watch")
        if case .sent(let message) = current {
            #expect(!message.read)
            #expect(message.open)
        }
    }

    /// `read` on a sent message is the inbox's flag, which released apps require: a receipt never takes its place.
    @Test func theInboxFlagIsNoReceipt() throws {
        let closed = Self.sent.replacingOccurrences(of: #""read":false"#, with: #""read":true"#)
        let item = try SHAFTJSON.decoder().decode(FeedItem.self, from: Data(closed.utf8))
        guard case .sent(let message) = item else { Issue.record("Expected a sent item"); return }
        #expect(message.read)
        #expect(item.readReceipt == nil)
    }

    @Test(arguments: [0, 1])
    func markReadAppliesOnlyToTheSelectedMessage(_ index: Int) async throws {
        let folder = try temporaryFolder("receipts")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, Self.accepted) }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder))
        let queue = ReceiptQueue(file: folder.appending(path: "receipts.json"))
        store.receipts = queue
        let chat = store.chat("example", .thread("web-1"))
        let decoder = SHAFTJSON.decoder()
        let items = try [Self.assistant, Self.sent].map { try decoder.decode(FeedItem.self, from: Data($0.utf8)) }
        var feed = try decoder.decode(Feed.self, from: DecodingTests.fixture("queued"))
        feed.content?.chat?.id = "web-1"
        feed.content?.items = items
        chat.apply(.feed(feed))
        let selected = try #require(chat.readTarget(for: items[index]))
        chat.markRead(selected)
        #expect(chat.isRead(items[index]))
        #expect(!chat.isRead(items[1 - index]))
        let event = try #require(queue.events.first)
        #expect(queue.events.count == 1)
        #expect(event.target == (index == 0 ? .chat(cid: "web-1", k: 1) : .message(file: "example.md")))
        #expect(event.state == .read)
        let sent = await eventually(within: .seconds(3)) { queue.events.isEmpty }
        #expect(sent)
        let request = try #require(server.requests.first)
        let body = try #require((request.json?["events"] as? [[String: Any]])?.first)
        #expect(Set(body.keys) == (index == 0 ? ["cid", "k", "state", "at"] : ["file", "state", "at"]))
        #expect(chat.isRead(items[index]))
        #expect(!chat.isRead(items[1 - index]))
    }

    @Test func watchPayloadAndRequestRoundTripWithOlderPayloadsStillDecodable() throws {
        let old = ["kind": WatchReplyPayload.kind, "instance": "example", "text": "Hi", "language": "en-US"]
        var reply = try #require(WatchReplyPayload(old))
        #expect(reply.cid == nil)
        #expect(reply.k == nil)
        #expect(reply.receiptTarget == nil)
        #expect(WatchRequest(["op": "latest", "instance": "example"]) == .latest(instance: "example"))

        reply.cid = "from"
        reply.k = 2
        reply.isRead = true
        let data = try PropertyListSerialization.data(fromPropertyList: reply.dictionary, format: .binary, options: 0)
        let dictionary = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        #expect(WatchReplyPayload(dictionary) == reply)

        let request = WatchRequest.receipt(event(2, source: .watch))
        let envelope = try PropertyListSerialization.data(fromPropertyList: request.dictionary, format: .binary, options: 0)
        let body = try #require(PropertyListSerialization.propertyList(from: envelope, format: nil) as? [String: Any])
        #expect(WatchRequest(body) == request)
        #expect(MailboxItem(kind: .request, dictionary: body) == .request(request))
    }

    @Test func watchDeskPostsWithTheWatchSource() async throws {
        let server = StubServer { _ in .json(200, Self.accepted) }
        let pending = event(2, state: .read)
        var answer: WatchAnswer?
        _ = await WatchDesk.handle(.receipt(pending), client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(answer == WatchAnswer())
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/receipts/example")
        let body = try #require((request.json?["events"] as? [[String: Any]])?.first)
        #expect(Set(body.keys) == ["cid", "k", "state", "at", "source"])
        #expect(body["cid"] as? String == "from")
        #expect(body["k"] as? Int == 2)
        #expect(body["state"] as? String == "read")
        #expect(body["source"] as? String == "watch")
        let stamp = try #require(body["at"] as? String)
        #expect(SHAFTJSON.parseStamp(stamp) == pending.at)
    }

    private func event(_ turn: Int, instance: String = "example", state: ReceiptState = .shown,
                       source: ReceiptEvent.Source? = nil) -> ReceiptEvent {
        ReceiptEvent(instance: instance, target: .chat(cid: "from", k: turn), state: state, at: Self.at, source: source)
    }

    private func send(_ queue: ReceiptQueue, to server: StubServer) async {
        let client = server.client
        await queue.flush { instance, events in await client.deliverReceipts(instance, events: events) }
    }
}

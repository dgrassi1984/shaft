import Foundation
import Testing
@testable import SHAFTKit

/// Unread (docs/app-api.md §24.2): every reply not read yet, across instances, one click from the sidebar.
@MainActor
struct UnreadTests {
    nonisolated static let list = #"""
    {"conversations":[
     {"instance":"wisp","cid":"web-bbbb000000000002","title":"October close","kind":"topic",
      "last":"2026-12-16T09:05:00+01:00","more":2,
      "replies":[{"key":"a3","ts":"2026-12-16T09:00:00+01:00","text":"Reconciled **214** accounts."},
                 {"key":"a4","ts":"2026-12-16T09:05:00+01:00","text":"Two left.","attachments":[]}]},
     {"instance":"ada","cid":"from","title":null,"kind":"main","last":"2026-12-16T08:00:00+01:00","more":0,
      "replies":[{"key":"s2026","ts":"2026-12-16T08:00:00+01:00","text":"Nightly report sent.",
                  "attachments":[{"name":"x.png","bytes":72,"image":true,"text":false,"url":"/app/v1/file/message/2026/0"}]}]}
    ],"count":2,"replies":5}
    """#

    func instances(_ rows: String) throws -> [InstanceRow] {
        try SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(#"{"instances":[\#(rows)],"badge":0}"#.utf8))
            .instances
    }

    static func row(_ name: String, unread: Bool, main: String = "null", threads: String = "null") -> String {
        #"{"name":"\#(name)","state":"idle","since":"","model":"m","usd_today":0,"line":"","last":null,"replying":false,"#
            + #""unread":\#(unread),"next_cycle":"","voice_mode":"off","unread_main":\#(main),"unread_threads":\#(threads)}"#
    }

    @Test func documentFocusIsHashableByChatAndPath() {
        let main = ChatTarget(instance: "example", cid: "from")
        let thread = ChatTarget(instance: "example", cid: "web-bbbb000000000002")
        let focus = DocumentFocus(chat: main, path: "a.md")
        #expect(focus == DocumentFocus(chat: main, path: "a.md"))
        #expect(Set([focus, DocumentFocus(chat: main, path: "a.md"),
                     DocumentFocus(chat: thread, path: "a.md"), DocumentFocus(chat: main, path: "b.md")]).count == 3)
    }

    @Test func theListDecodesConversationsAndTheirRepliesNewestFirst() throws {
        let answer = try SHAFTJSON.decoder().decode(UnreadResponse.self, from: Data(Self.list.utf8))
        #expect(answer.conversations.map(\.id) == ["wisp/web-bbbb000000000002", "ada/from"])
        let thread = answer.conversations[0]
        #expect(thread.chat == ChatTarget(instance: "wisp", cid: "web-bbbb000000000002"))
        #expect(thread.chat.ref == .thread("web-bbbb000000000002"))
        #expect(thread.count == 4)              // two shown, two earlier left out
        #expect(thread.replies.map(\.key) == ["a3", "a4"])
        #expect(thread.lastDate == SHAFTJSON.parseStamp("2026-12-16T09:05:00+01:00"))
        let main = answer.conversations[1]
        #expect(main.isMain && main.title == nil && main.chat.ref == .from)
        #expect(thread.replies.allSatisfy { $0.attachments.isEmpty })
        #expect(main.replies[0].attachments == [Attachment(name: "x.png", bytes: 72, image: true, text: false,
                                                           url: "/app/v1/file/message/2026/0")])
    }

    @Test func markingReadEchoesTheServersOwnStampSoALaterReplyStaysUnread() throws {
        let answer = try SHAFTJSON.decoder().decode(UnreadResponse.self, from: Data(Self.list.utf8))
        let body = String(decoding: try SHAFTJSON.encoder().encode(UnreadReadRequest(answer.conversations)), as: UTF8.self)
        // Not re-formatted in UTC: the server compares its own stamps.
        #expect(body == #"{"conversations":[{"cid":"web-bbbb000000000002","instance":"wisp","last":"2026-12-16T09:05:00+01:00"},"#
                + #"{"cid":"from","instance":"ada","last":"2026-12-16T08:00:00+01:00"}]}"#)
    }

    @Test func theSidebarCountsEachUnreadConversationOnce() throws {
        let rows = try instances([Self.row("wisp", unread: true, main: "true", threads: "2"),
                                  Self.row("ada", unread: true, main: "false", threads: "1"),
                                  Self.row("old", unread: true),                       // a server before the split
                                  Self.row("calm", unread: false, main: "false", threads: "0")].joined(separator: ","))
        #expect(rows.unreadConversations == 5)
        #expect(try instances(Self.row("calm", unread: false)).unreadConversations == 0)
    }

    @Test func markReadDropsTheRowsAtOnceAndSendsTheShownStamp() async throws {
        let sent = Locked<[String: Any]?>(nil)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/unread/read":
                sent.set(request.json)
                return .json(200, #"{"marked":1,"skipped":[],"badge":0}"#)
            case "/app/v1/unread":
                return .json(200, sent.get() == nil ? Self.list : #"{"conversations":[],"count":0,"replies":0}"#)
            default: return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }
        let store = UnreadStore(client: server.client)
        await store.refresh()
        #expect(store.conversations.count == 2 && store.replies == 5)
        #expect(await store.markRead([store.conversations[0]]))
        let marks = try #require(sent.get()?["conversations"] as? [[String: String]])
        #expect(marks == [["instance": "wisp", "cid": "web-bbbb000000000002", "last": "2026-12-16T09:05:00+01:00"]])
        #expect(store.conversations.isEmpty && store.error == nil)
    }

    @Test func aRefusedMarkKeepsTheListAndSaysWhy() async throws {
        let server = StubServer { request in
            request.path == "/app/v1/unread/read"
                ? .json(400, #"{"error":{"code":"bad_request","message":"conversations must be a list."}}"#)
                : .json(200, Self.list)
        }
        let store = UnreadStore(client: server.client)
        await store.refresh()
        #expect(await store.markRead(store.conversations) == false)
        #expect(store.conversations.count == 2)
        #expect(store.error == "conversations must be a list.")
    }

    @Test func aSkippedMarkIsNotASuccess() async throws {
        let server = StubServer { request in
            request.path == "/app/v1/unread/read"
                ? .json(200, #"{"marked":0,"skipped":["wisp/web-bbbb000000000002"],"badge":1}"#)
                : .json(200, Self.list)
        }
        let store = UnreadStore(client: server.client)
        await store.refresh()
        #expect(await store.markRead([store.conversations[0]]) == false)
        #expect(store.error == "1 conversation could not be marked read.")
        #expect(store.conversations.count == 2)     // still unread on the server: listed again
    }

    @Test func theDemoListsItsUnreadRepliesAndMarksThemRead() async throws {
        let root = FileManager.default.temporaryDirectory.appending(path: "shaft-demo-unread-\(UUID().uuidString)")
        let session = SHAFTSession(pairing: PairingStore(store: MemoryCredentialStore()),
                                   outbox: try Outbox(directory: root.appending(path: "outbox")),
                                   drafts: DraftStore(directory: root.appending(path: "drafts")))
        session.startDemo()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        guard case .value(let answer, _) = try await client.unread() else { Issue.record("no list"); return }
        #expect(!answer.conversations.isEmpty)
        #expect(answer.conversations.allSatisfy { !$0.replies.isEmpty && $0.replies.allSatisfy { !$0.text.isEmpty } })
        _ = try await client.markUnreadRead(UnreadReadRequest(answer.conversations))
        guard case .value(let after, _) = try await client.unread() else { Issue.record("no list"); return }
        #expect(after.conversations.isEmpty)
    }
}

/// A value the stub server's handler writes and the test reads.
private final class Locked<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Value

    init(_ value: Value) { self.value = value }

    func get() -> Value { lock.withLock { value } }
    func set(_ value: Value) { lock.withLock { self.value = value } }
}

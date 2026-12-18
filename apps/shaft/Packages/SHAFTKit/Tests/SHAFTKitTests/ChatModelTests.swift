import Foundation
import Testing
@testable import SHAFTKit

struct ChatModelTests {
    private static let menu = """
    {"own":{"model":"codex/gpt-6.2-sol","name":"GPT-6.2 Sol","effort":null},
     "backends":[{"id":"claudecode","label":"Claude Code"}],
     "choices":[{"model":"claudecode/claude-opus-5-5","name":"Claude Opus 5.5","backend":"claudecode","efforts":["medium","high"]}]}
    """

    @Test func modelActionsUseTheChatContract() async throws {
        let server = StubServer { request in
            .json(200, request.method == "GET" ? Self.menu : #"{"said":"done"}"#)
        }
        let menu = try await server.client.chatModels("example")
        #expect(menu.own.effort == nil)
        #expect(menu.backends.first?.id == "claudecode")
        #expect(menu.choices.first?.efforts == ["medium", "high"])
        _ = try await server.client.setChatModel("example", cid: "from", model: "claudecode/claude-opus-5-5",
                                                effort: "high", once: true)
        _ = try await server.client.setChatModel("example", cid: "from", model: "", effort: "", once: false)
        _ = try await server.client.reopen("example", cid: "web-1")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/chat-models/example", "/app/v1/chat/example/model",
                                         "/app/v1/chat/example/model", "/app/v1/chat/example/reopen"])
        #expect(requests.map(\.method) == ["GET", "POST", "POST", "POST"])
        let pick = try #require(requests[1].json)
        #expect(pick["cid"] as? String == "from")
        #expect(pick["model"] as? String == "claudecode/claude-opus-5-5")
        #expect(pick["effort"] as? String == "high")
        #expect(pick["once"] as? Bool == true)
        let reset = try #require(requests[2].json)
        #expect(reset["model"] as? String == "")
        #expect(reset["effort"] as? String == "")
        #expect(reset["once"] as? Bool == false)
        #expect(requests[3].json?["cid"] as? String == "web-1")
    }

    @Test func feedPicksAndReasonsRoundTripAndOlderFeedsDecode() throws {
        let decoder = SHAFTJSON.decoder()
        let pick: [String: Any] = ["model": "codex/gpt-6.2-sol", "name": "GPT-6.2 Sol", "effort": "high"]
        let once = pick.merging(["once": true]) { _, new in new }
        let fallback = pick.merging(["fallback": "Claude Opus"]) { _, new in new }
        var object = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("queued")) as? [String: Any])
        var info = try #require(object["chat"] as? [String: Any])
        info["model"] = pick
        info["model_once"] = once
        object["chat"] = info
        var queued = try #require(object["queued"] as? [[String: Any]])
        queued[0]["model"] = once
        object["queued"] = queued
        var items = try #require(object["items"] as? [[String: Any]])
        let index = try #require(items.firstIndex { $0["type"] as? String == "assistant" })
        items[index]["model"] = fallback
        object["items"] = items
        object["can_reopen"] = false
        let feed = try decoder.decode(Feed.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(feed.content?.canReopen == false)
        #expect(feed.content?.chat?.model?.effort == "high")
        #expect(feed.content?.chat?.modelOnce?.once == true)
        #expect(feed.content?.queued.first?.model?.once == true)
        guard case .assistant(let answer) = feed.content?.items[index] else {
            Issue.record("Expected an assistant answer"); return
        }
        #expect(answer.model?.fallback == "Claude Opus")
        #expect(try decoder.decode(Feed.self, from: SHAFTJSON.encoder().encode(feed)) == feed)

        object.removeValue(forKey: "can_reopen")
        info.removeValue(forKey: "model")
        info.removeValue(forKey: "model_once")
        object["chat"] = info
        queued[0].removeValue(forKey: "model")
        object["queued"] = queued
        items[index].removeValue(forKey: "model")
        object["items"] = items
        let old = try decoder.decode(Feed.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(old.content?.canReopen == nil)
        #expect(old.content?.chat?.model == nil)
        #expect(old.content?.chat?.modelOnce == nil)
        #expect(old.content?.queued.first?.model == nil)
        guard case .assistant(let oldAnswer) = old.content?.items[index] else {
            Issue.record("Expected an assistant answer"); return
        }
        #expect(oldAnswer.model == nil)
    }

    @Test func archiveReasonsAreOptional() throws {
        let decoder = SHAFTJSON.decoder()
        let ended = try decoder.decode(Feed.self, from: DecodingTests.fixture("ended"))
        #expect(ended.content?.canReopen == true)
        let item = try decoder.decode(EndedItem.self, from: Data(
            #"{"key":"ended","ts":"2026-12-01T10:00:00Z","why":"meeting"}"#.utf8))
        #expect(item.why == "meeting")
        let older = try decoder.decode(EndedItem.self, from: Data(
            #"{"key":"ended","ts":"2026-12-01T10:00:00Z"}"#.utf8))
        #expect(older.why == nil)
        let list = try decoder.decode(ChatsResponse.self, from: Data(
            #"{"chats":[{"id":"web-1","created":"2026-12-01T10:00:00Z","ended":"2026-12-01T11:00:00Z","excerpt":"Test","messages":1,"why":"reminder"}]}"#.utf8))
        #expect(list.chats.first?.why == "reminder")
        #expect(try decoder.decode(ChatsResponse.self, from: SHAFTJSON.encoder().encode(list)) == list)
        var old = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("chats")) as? [String: Any])
        var rows = try #require(old["chats"] as? [[String: Any]])
        for index in rows.indices { rows[index].removeValue(forKey: "why") }
        old["chats"] = rows
        #expect(try decoder.decode(ChatsResponse.self, from: JSONSerialization.data(withJSONObject: old)).chats.allSatisfy { $0.why == nil })
    }
}

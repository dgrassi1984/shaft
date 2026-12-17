import Foundation
import Testing
@testable import SHAFTKit

struct ReactionTests {
    private static let messages = [
        #"{"type":"user","key":"u0","k":0,"ts":"2026-01-01T00:00:00Z","text":"Hi","interjected":false,"attachments":[],"edits":[],"deleted":[],"comments":[],"feedback":[]}"#,
        #"{"type":"assistant","key":"a1","k":1,"ts":"2026-01-01T00:00:00Z","content":"Hi","activity":[],"incomplete":false,"docs":[],"answered":[],"opened":[],"last":true}"#,
        #"{"type":"sent","key":"sexample.md","file":"example.md","ts":"2026-01-01T00:00:00Z","kind":"message","read":true,"text":"Hi","attachments":[]}"#,
        #"{"type":"later","key":"bexample.md","file":"example.md","ts":"2026-01-01T00:00:00Z","text":"Hi","read":true,"attachments":[],"comments":[]}"#,
    ]

    @Test(arguments: messages)
    func reactionsDecodeFromNewAndOldFeeds(_ message: String) throws {
        let decoder = SHAFTJSON.decoder()
        let old = try decoder.decode(FeedItem.self, from: Data(message.utf8))
        #expect(old.reactions.isEmpty)

        let withReactions = message.dropLast() + #","reactions":[{"by":"operator","emoji":"❤️"},{"by":"instance","emoji":"👍"}]}"#
        let current = try decoder.decode(FeedItem.self, from: Data(withReactions.utf8))
        #expect(current.reactions == [Reaction(by: "operator", emoji: "❤️"), Reaction(by: "instance", emoji: "👍")])
        let encoded = try SHAFTJSON.encoder().encode(current)
        #expect(try decoder.decode(FeedItem.self, from: encoded) == current)
    }

    @Test func togglingReplacesOrRemovesOnlyTheOperatorReaction() {
        let instance = Reaction(by: "instance", emoji: "👍")
        let heart = Reaction(by: "operator", emoji: "❤️")
        let laugh = Reaction(by: "operator", emoji: "😂")
        #expect(Reaction.applying(operatorEmoji: "❤️", to: [instance]) == [heart, instance])
        #expect(Reaction.applying(operatorEmoji: "😂", to: [heart, instance]) == [laugh, instance])
        #expect(Reaction.applying(operatorEmoji: "❤️", to: [heart, instance]) == [instance])
        #expect(Reaction.applying(operatorEmoji: "", to: [heart, instance]) == [instance])
    }

    @Test func reactPostsTheExactBodyForEachTargetKind() async throws {
        let server = StubServer { _ in
            .json(200, #"{"ok":true,"reactions":[{"by":"instance","emoji":"👍"}]}"#)
        }
        let expected = [Reaction(by: "instance", emoji: "👍")]
        #expect(try await server.client.react(instance: "example", cid: "thread-7", k: 0, emoji: "👍") == expected)
        #expect(try await server.client.react(instance: "example", file: "example.md", emoji: "") == expected)
        let requests = server.requests
        #expect(requests.map(\.method) == ["POST", "POST"])
        #expect(requests.map(\.path) == Array(repeating: "/app/v1/chat/example/react", count: 2))
        let turn = try #require(requests.first?.json)
        #expect(Set(turn.keys) == ["cid", "k", "emoji"])
        #expect(turn["cid"] as? String == "thread-7")
        #expect(turn["k"] as? Int == 0)
        #expect(turn["emoji"] as? String == "👍")
        #expect(requests.last?.json as? [String: String] == ["file": "example.md", "emoji": ""])
    }
}

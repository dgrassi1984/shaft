import Foundation
import Testing
@testable import SHAFTKit

struct WaitingMessageEditTests {
    @Test func feedDecodesEditMetadataAndOlderEntries() throws {
        var json = try #require(JSONSerialization.jsonObject(with: APIClientTests.idle) as? [String: Any])
        let timestamp = "2026-11-10T10:00:00Z"
        let queued: [String: Any] = ["key": "q", "mid": "m", "text": "queued", "attachments": []]
        let later: [String: Any] = [
            "type": "later", "key": "b", "file": "note.md", "ts": timestamp,
            "text": "later", "read": false, "attachments": [], "comments": [],
        ]
        json["queued"] = [
            queued,
            queued.merging(["key": "q-edited", "edited": timestamp]) { _, new in new },
            queued.merging(["key": "q-null", "edited": NSNull()]) { _, new in new },
        ]
        json["items"] = [
            later,
            later.merging(["key": "b-edited", "editable": true, "edited": timestamp]) { _, new in new },
            later.merging(["key": "b-null", "editable": false, "edited": NSNull()]) { _, new in new },
        ]

        let feed = try SHAFTJSON.decoder().decode(Feed.self, from: JSONSerialization.data(withJSONObject: json))
        let content = try #require(feed.content)
        let notes = content.items.compactMap { item -> LaterItem? in
            if case .later(let note) = item { return note }
            return nil
        }
        let edited = try #require(ISO8601DateFormatter().date(from: timestamp))
        #expect(content.queued.map(\.edited) == [nil, edited, nil])
        #expect(notes.map(\.editable) == [nil, true, false])
        #expect(notes.map(\.edited) == [nil, edited, nil])
    }

    @Test func editRequestsSendTheTextAndMatchingIdentifier() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"edited"}"#) }
        let client = server.client
        let requeued = try await client.requeue("example", mid: "m1", text: "new\ntext", cid: "web-a")
        _ = try await client.requeue("example", mid: "m2", text: "")
        let recycled = try await client.recycle("example", mid: "m3", file: "ignored.md", text: "new note")
        _ = try await client.recycle("example", mid: nil, file: "note.md", text: "old note, edited")

        #expect(requeued.said == "edited")
        #expect(recycled.said == "edited")
        let requests = server.requests
        #expect(requests.map(\.method) == ["POST", "POST", "POST", "POST"])
        #expect(requests.map(\.path) == [
            "/app/v1/chat/example/requeue", "/app/v1/chat/example/requeue",
            "/app/v1/chat/example/recycle", "/app/v1/chat/example/recycle",
        ])
        #expect(requests.map { $0.json as? [String: String] } == [
            ["mid": "m1", "text": "new\ntext", "cid": "web-a"],
            ["mid": "m2", "text": ""],
            ["mid": "m3", "text": "new note"],
            ["file": "note.md", "text": "old note, edited"],
        ])
    }
}

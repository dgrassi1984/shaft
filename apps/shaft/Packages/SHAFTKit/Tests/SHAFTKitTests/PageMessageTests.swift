import Foundation
import Testing
@testable import SHAFTKit

struct PageMessageTests {
    @Test(arguments: [
        ("Buy\u{200B} it\u{202E}!", "Buy it!"),
        ("a\r\nb\u{2028}c", "a\nb\nc"),
        ("a\n\n\n\nb", "a\n\nb"),
        ("a \t\u{00A0} b", "a b"),
        ("x\u{E0041}\u{E0042}", "x"),
        ("\u{3164}\u{2800}", ""),
        (" \na \r b\u{2029}c\u{0085}d\u{000B}e\u{000C}f\u{2003}g\u{0000}\u{E000}\u{0378}\n", "a\nb\nc\nd\ne\nf g"),
        ("👩‍🔬", "👩🔬"),
    ])
    func cleansUnicode(_ vector: (input: String, expected: String)) {
        let (input, expected) = vector
        #expect(PageMessage.clean(input).unicodeScalars.elementsEqual(expected.unicodeScalars))
    }

    @Test func requiresRecentUnspentTouchAndClosedSheet() {
        var gate = PageMessage.Gate()
        #expect(gate.propose("Example", at: 1) == .failure(.noTouch))
        gate.recordTouch(at: 1)
        #expect(gate.propose("Example", at: 6.01) == .failure(.noTouch))
        gate.recordTouch(at: 7)
        #expect(gate.propose(" Example ", at: 12) == .success("Example"))
        gate.recordTouch(at: 13)
        #expect(gate.propose("Example", at: 13) == .failure(.open))
        gate.close(at: 14)
        #expect(gate.propose("Example", at: 15.99) == .failure(.cooldown))
        #expect(gate.propose("Example", at: 16) == .failure(.noTouch))
        gate.recordTouch(at: 16)
        #expect(gate.propose("Example", at: 16) == .success("Example"))
        gate.close(at: 16)
        gate.recordTouch(at: 17)
        gate.resetTouch()
        #expect(gate.propose("Example", at: 18) == .failure(.noTouch))
    }

    @Test func refusesEmptyAndCountsScalarsWithoutCutting() {
        var gate = PageMessage.Gate()
        gate.recordTouch(at: 1)
        let limit = String(repeating: "e\u{0301}", count: PageMessage.limit / 2)
        #expect(gate.propose(" \u{200B} ", at: 1) == .failure(.empty))
        #expect(gate.propose(limit + "x", at: 1) == .failure(.tooLong))
        #expect(gate.propose(limit, at: 1) == .success(limit))
    }

    @Test func optionalMetadataSurvivesFeedCoding() throws {
        let decoder = SHAFTJSON.decoder()
        let encoder = SHAFTJSON.encoder()
        let body = """
            "type":"user","key":"u1","k":1,"ts":"2026-01-01T12:00:00Z","text":"Example",
            "interjected":false,"attachments":[],"edits":[],"deleted":[],"comments":[],"feedback":[]
            """
        let old = try decoder.decode(FeedItem.self, from: Data("{\(body)}".utf8))
        guard case .user(let oldTurn) = old else { Issue.record("Expected a user turn"); return }
        #expect(oldTurn.page == nil)
        let withPage = """
            {\(body),"page":{"slug":"board","title":"Board"}}
            """
        let item = try decoder.decode(FeedItem.self, from: Data(withPage.utf8))
        guard case .user(let turn) = item else { Issue.record("Expected a user turn"); return }
        #expect(turn.page?.slug == "board")
        #expect(turn.page?.title == "Board")
        #expect(turn.text == "Example")
        #expect(try decoder.decode(FeedItem.self, from: encoder.encode(item)) == item)
        let queued = #"{"key":"queue-1","mid":"1","text":"Example","attachments":[]"#
        #expect(try decoder.decode(QueuedMessage.self, from: Data("\(queued)}".utf8)).page == nil)
        #expect(try decoder.decode(QueuedMessage.self, from: Data("\(queued),\"page\":{\"slug\":\"board\",\"title\":\"Board\"}}".utf8)).page?.slug == "board")
        #expect(try decoder.decode(ArtifactState.self, from: Data(#"{"slug":"board","json":"{}"}"#.utf8)).rev == nil)
        #expect(try decoder.decode(ArtifactState.self, from: Data(#"{"slug":"board","json":"{}","rev":"r1"}"#.utf8)).rev == "r1")
    }

    @Test @MainActor func sendsExactBodyAndDecodesStaleError() async throws {
        let server = StubServer { request in
            if request.json?["rev"] as? String == "old" {
                return .json(409, #"{"error":{"code":"stale","message":"The page changed."}}"#)
            }
            return .json(200, #"{"said":"sent","chat":"web-1","title":"Board"}"#)
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        let mid = "12345678-1234-1234-1234-123456789abc"
        let sent = try await store.sendPageMessage(slug: "board", version: "v1", rev: "r1", text: "A\nB", edited: true, mid: mid)
        #expect(sent.said == "sent")
        #expect(sent.chat == "web-1")
        #expect(sent.title == "Board")
        do {
            _ = try await store.sendPageMessage(slug: "board", version: "v1", rev: "old", text: "A\nB", edited: true, mid: mid)
            Issue.record("Expected a stale error")
        } catch let error as APIError {
            #expect(error.status == 409)
            #expect(error.code == "stale")
            #expect(error.message == "The page changed.")
        }
        let requests = server.requests
        try #require(requests.count == 2)
        for request in requests {
            #expect(request.method == "POST")
            #expect(request.path == "/app/v1/artifacts/example/message")
            let body = try #require(request.json)
            #expect(Set(body.keys) == ["slug", "version", "rev", "text", "edited", "mid", "surface"])
            #expect(body["slug"] as? String == "board")
            #expect(body["version"] as? String == "v1")
            #expect(body["text"] as? String == "A\nB")
            #expect(body["edited"] as? Bool == true)
            #expect(body["mid"] as? String == mid)
            let surface = try JSONSerialization.data(withJSONObject: try #require(body["surface"]))
            #expect(try SHAFTJSON.decoder().decode(MessageSurface.self, from: surface) == .device)
        }
        #expect(requests[0].json?["rev"] as? String == "r1")
        #expect(requests[1].json?["rev"] as? String == "old")
    }
}

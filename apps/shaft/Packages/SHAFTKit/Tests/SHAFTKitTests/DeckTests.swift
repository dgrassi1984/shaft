import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct DeckTests {
    nonisolated private static let route = "/app/v1/artifacts/example"
    nonisolated private static let imagePath = "images/q1_costs+sales.png"

    @Test func oldArtifactResponsesAndCommentAnchorsStillDecode() throws {
        let decoder = SHAFTJSON.decoder()
        let list = try Self.fixture("artifacts")
        let page = try Self.fixture("artifact-page")
        #expect(try decoder.decode(ArtifactsList.self, from: Self.data(list)).artifacts.first?.kind == "page")
        #expect(try decoder.decode(ArtifactPage.self, from: Self.data(page)).kind == "page")

        let entries = try #require(list["artifacts"] as? [[String: Any]])
        let dir = try #require(list["dir"] as? String)
        let oldList: [String: Any] = ["dir": dir, "artifacts": entries.map { entry in
            entry.filter { $0.key != "kind" }
        }]
        let oldPage = page.filter { $0.key != "kind" }
        #expect(try decoder.decode(ArtifactsList.self, from: Self.data(oldList)).artifacts.first?.kind == "page")
        #expect(try decoder.decode(ArtifactPage.self, from: Self.data(oldPage)).kind == "page")

        let document = try decoder.decode(DocumentDetail.self, from: DecodingTests.fixture("doc-comments"))
        let anchor = try #require(document.threads.first?.anchor)
        let encoded = try SHAFTJSON.encoder().encode(anchor)
        let fields = try #require(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        #expect(Set(fields.keys) == ["exact", "prefix", "suffix", "start"])
    }

    @Test func aDeckRefreshKeepsItsHTMLAndRefreshesThreadsAndImages() async throws {
        let thread = try Self.deckThread()
        let pageV1 = try Self.page(version: "v1", revision: "", threads: [])
        let pageV2 = try Self.page(version: "v2", revision: "c1", threads: [thread])
        let first = Atomic(true)
        let comments = Atomic(false)
        let server = StubServer { request in
            let initial = first.load(ordering: .relaxed)
            switch request.path {
            case Self.route:
                return .json(200, Self.list(initial ? "v1" : "v2", comments.load(ordering: .relaxed) ? "c1" : ""))
            case Self.route + "/page":
                return .data(comments.load(ordering: .relaxed) ? pageV2 : pageV1)
            case Self.route + "/deck":
                return .json(200, Self.state("v2"))
            case Self.route + "/deck/image":
                return .json(200, #"{"path":"images/q1_costs+sales.png","sha":"new","data":"data:image/png;base64,abc="}"#)
            default:
                return .json(200, #"{"said":"kept","thread":"c3"}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("ledger-board")
        let original = try #require(store.open)
        #expect(original.kind == "deck")
        #expect(store.list?.artifacts.first?.kind == "deck")
        #expect(store.deckState?.version == "v1")

        first.store(false, ordering: .relaxed)
        await store.follow()
        #expect(store.deckState?.version == "v2")
        #expect(store.deckState?.images[Self.imagePath]?.sha == "new")
        #expect(store.open?.version == "v2")
        #expect(store.open?.html == original.html)
        #expect(server.requests.filter { $0.path.hasSuffix("/page") }.count == 1)

        let image = try await store.deckImage(slug: "ledger-board", path: Self.imagePath)
        #expect(image.path == Self.imagePath)
        #expect(image.data == "data:image/png;base64,abc=")
        #expect(server.requests.last?.query("path") == Self.imagePath)
        #expect(server.requests.last?.query("slug") == "ledger-board")

        comments.store(true, ordering: .relaxed)
        await store.follow()
        let anchor = try #require(store.open?.threads.first?.anchor)
        #expect(anchor.slide == "costs")
        #expect(anchor.el == "0/1")
        #expect(anchor.kind == "table")
        #expect(store.open?.html == original.html)
        #expect(store.open?.commentsRev == "c1")
        #expect(server.requests.filter { $0.path.hasSuffix("/deck") }.count == 1)

        #expect(await store.comment(anchor: anchor, text: "Check costs", send: .keep))
        let posted = try #require(server.requests.first { $0.method == "POST" }?.json)
        #expect(posted["sha"] as? String == "v2")
        let sentAnchor = try #require(posted["anchor"] as? [String: Any])
        #expect(sentAnchor["slide"] as? String == "costs")
        #expect(sentAnchor["el"] as? String == "0/1")
        #expect(sentAnchor["kind"] as? String == "table")
    }

    @Test func overlappingPollsReadTheLatestDeckAfterTheInFlightRead() async throws {
        let page = try Self.page(version: "v1", revision: "", threads: [])
        let started = Atomic(false)
        let release = AsyncStream<Void>.makeStream()
        let version = Atomic(1)
        let server = StubServer { request in
            let current = version.load(ordering: .relaxed)
            switch request.path {
            case Self.route: return .json(200, Self.list("v\(current)", ""))
            case Self.route + "/page": return .data(page)
            case Self.route + "/deck" where current == 2:
                var held = StubServer.Response.json(200, Self.state("v2"))
                held.beforeReply = {
                    started.store(true, ordering: .relaxed)
                    for await _ in release.stream { break }
                }
                return held
            case Self.route + "/deck" where current == 3:
                return .json(500, #"{"error":{"code":"internal","message":"down"}}"#)
            default: return .json(200, Self.state("v\(current)"))
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("ledger-board")

        version.store(2, ordering: .relaxed)
        let first = Task { await store.follow() }
        defer { release.continuation.finish() }
        let deadline = ContinuousClock.now + .seconds(2)
        while !started.load(ordering: .relaxed), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        let didStart = started.load(ordering: .relaxed)
        try #require(didStart)

        version.store(3, ordering: .relaxed)
        var secondEntered = false
        let second = Task {
            secondEntered = true
            await store.follow()
        }
        while !secondEntered { await Task.yield() }
        #expect(server.requests.filter { $0.path.hasSuffix("/deck") }.count == 1)
        release.continuation.yield(())
        await first.value
        await second.value
        #expect(store.deckState?.version == "v2")
        #expect(store.stale?.contains("down") == true)
        #expect(store.error == nil)

        version.store(4, ordering: .relaxed)
        await store.follow()
        #expect(store.deckState?.version == "v4")
        #expect(store.stale == nil)
        #expect(server.requests.filter { $0.path.hasSuffix("/deck") }.count == 3)
    }

    nonisolated private static func list(_ version: String, _ revision: String) -> String {
        """
        {"dir":"notes/artifacts","artifacts":[{"slug":"ledger-board","title":"Board","kind":"deck",
        "mtime":"2026-11-28T18:00:00+01:00","bytes":10,"version":"\(version)","problems":[],"comments_rev":"\(revision)"}]}
        """
    }

    nonisolated private static func state(_ version: String) -> String {
        """
        {"slug":"ledger-board","title":"Board","version":"\(version)","size":"16:9","css":"",
        "order":["costs"],"skipped":[],"problems":[],"slides":[{"id":"costs","sha":"slide","html":"<section id='costs'></section>"}],
        "images":{"\(imagePath)":{"sha":"new"}}}
        """
    }

    private static func page(version: String, revision: String, threads: [[String: Any]]) throws -> Data {
        var page = try fixture("artifact-page")
        page["kind"] = "deck"
        page["version"] = version
        page["comments_rev"] = revision
        page["threads"] = threads
        page["html"] = #"<script type="application/json" id="shaft-deck">"# + state(version) + "</script>"
        return try data(page)
    }

    private static func deckThread() throws -> [String: Any] {
        let document = try fixture("doc-comments")
        var thread = try #require((document["threads"] as? [[String: Any]])?.first)
        var anchor = try #require(thread["anchor"] as? [String: Any])
        anchor["slide"] = "costs"
        anchor["el"] = "0/1"
        anchor["kind"] = "table"
        thread["doc"] = "notes/artifacts/ledger-board/"
        thread["anchor"] = anchor
        return thread
    }

    private static func fixture(_ name: String) throws -> [String: Any] {
        try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture(name)) as? [String: Any])
    }

    private static func data(_ object: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: object)
    }
}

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

    @Test func aPageListedAsADeckDoesNotAdoptEmbeddedDeckState() async throws {
        let deck = try Self.page(version: "v1", revision: "", threads: [])
        var page = try #require(JSONSerialization.jsonObject(with: deck) as? [String: Any])
        page["kind"] = "page"
        let payload = try Self.data(page)
        let server = StubServer { request in
            switch request.path {
            case Self.route: return .json(200, Self.list("v1", ""))
            case Self.route + "/page": return .data(payload)
            default: return .json(404, "{}")
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("ledger-board")
        #expect(store.list?.artifacts.first?.kind == "deck")
        #expect(store.open?.kind == "page")
        #expect(store.deckState == nil)
        #expect(store.deckHTMLVersion == nil)
        #expect(server.requests.map(\.path) == [Self.route, Self.route + "/page"])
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

    @Test func aSaveWinsOverAnInFlightPollAndAConflictAdoptsTheServersState() async throws {
        let page = try Self.page(version: "v1", revision: "", threads: [])
        let version = Atomic(1)
        let started = Atomic(false)
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let server = StubServer { request in
            let current = version.load(ordering: .relaxed)
            switch (request.method, request.path) {
            case ("GET", Self.route): return .json(200, Self.list("v\(current)", ""))
            case ("GET", Self.route + "/page"): return .data(page)
            case ("GET", Self.route + "/deck"):
                var held = StubServer.Response.json(200, Self.state("v2"))
                held.beforeReply = {
                    started.store(true, ordering: .relaxed)
                    for await _ in release.stream { break }
                }
                return held
            case ("POST", Self.route + "/deck") where current == 2:
                version.store(3, ordering: .relaxed)
                return .json(200, Self.state("v3"))
            case ("POST", Self.route + "/deck"):
                version.store(4, ordering: .relaxed)
                return .json(409, """
                    {"error":{"code":"changed","message":"Someone changed the slide.","state":\(Self.state("v4"))}}
                    """)
            default: return .json(404, "{}")
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("ledger-board")
        version.store(2, ordering: .relaxed)
        let poll = Task { await store.follow() }
        let deadline = ContinuousClock.now + .seconds(2)
        while !started.load(ordering: .relaxed), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        let didStart = started.load(ordering: .relaxed)
        try #require(didStart)
        let edit = try JSONDecoder().decode(DeckEdit.self, from: Data(
            #"{"base":{"deck":"manifest","slides":{"costs":"slide"}},"slides":{"costs":null}}"#.utf8))
        let saved = try await store.editDeck(slug: "ledger-board", edit: edit)
        #expect(saved.version == "v3")
        #expect(store.open?.version == "v3")
        release.continuation.yield(())
        await poll.value
        await store.follow()
        #expect(store.deckState?.version == "v3")
        #expect(server.requests.filter { $0.method == "GET" && $0.path.hasSuffix("/deck") }.count == 1)
        let body = try #require(server.requests.first { $0.method == "POST" }?.json)
        #expect(Set(body.keys) == ["slug", "base", "slides"])
        #expect(body["slug"] as? String == "ledger-board")
        #expect((body["slides"] as? [String: Any])?["costs"] is NSNull)
        do {
            _ = try await store.editDeck(slug: "ledger-board", edit: edit)
            Issue.record("Expected a changed response")
        } catch APIError.server(let status, let error) {
            #expect(status == 409)
            #expect(error.code == "changed")
            #expect(error.state?.sha == "manifest")
            #expect(error.state?.version == "v4")
        }
        #expect(store.deckState?.version == "v4")
        #expect(store.open?.version == "v4")
    }

    @Test func aSaveThatReturnsAfterDeletionDoesNotReopenTheDeck() async throws {
        let page = try Self.page(version: "v1", revision: "", threads: [])
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let server = StubServer { request in
            switch request.path {
            case Self.route: return .json(200, Self.list("v1", ""))
            case Self.route + "/page": return .data(page)
            case Self.route + "/deck":
                var response = StubServer.Response.json(200, Self.state("v2"))
                response.beforeReply = {
                    for await _ in release.stream { break }
                }
                return response
            case Self.route + "/delete": return .json(200, #"{"said":"deleted","pins":[]}"#)
            default: return .json(404, "{}")
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("ledger-board")
        try #require(store.deckState?.version == "v1")
        let edit = try JSONDecoder().decode(DeckEdit.self, from: Data(
            #"{"base":{"deck":"manifest","slides":{"costs":"slide"}},"slides":{"costs":null}}"#.utf8))
        let save = Task { try await store.editDeck(slug: "ledger-board", edit: edit) }
        let deadline = ContinuousClock.now + .seconds(2)
        while !server.requests.contains(where: { $0.path == Self.route + "/deck" }), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(server.requests.contains { $0.path == Self.route + "/deck" })

        #expect(await store.delete("ledger-board"))
        release.continuation.finish()
        _ = try await save.value
        #expect(store.open == nil)
        #expect(store.deckState == nil)
        #expect(store.deckHTMLVersion == nil)
        #expect(store.list?.artifacts.isEmpty == true)
    }

    @Test func historyRestoreAndGoogleExportUseTheDeckRoutes() async throws {
        let page = try Self.page(version: "v1", revision: "", threads: [])
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.route + "/page"):
                return .data(page)
            case ("GET", Self.route + "/deck/versions"):
                return .json(200, #"{"versions":[{"version":"v2","at":"2026-11-28T17:00:00Z","by":"operator","slides":["costs"]}]}"#)
            case ("GET", Self.route + "/deck/version"):
                return .json(200, Self.state("v2").replacingOccurrences(of: #"{"sha":"new"}"#,
                                         with: #"{"sha":"new","data":"data:image/png;base64,abc="}"#))
            case ("POST", Self.route + "/deck/restore") where request.json?["live"] as? String == "v1":
                return .json(409, """
                    {"error":{"code":"changed","message":"The current deck has changed.","state":\(Self.state("v3"))}}
                    """)
            case ("POST", Self.route + "/deck/restore"): return .json(200, Self.state("v4"))
            case ("GET", Self.route + "/deck/google"):
                return .json(200, #"{"accounts":[{"alias":"work","email":"a@example.com","ready":true,"why":""}]}"#)
            case ("POST", Self.route + "/deck/google"):
                return .json(200, #"{"url":"https://docs.google.com/presentation/d/example/edit"}"#)
            default: return .json(404, "{}")
            }
        }
        let client = server.client
        let rows = try await client.deckVersions("example", slug: "ledger-board")
        #expect(rows.map(\.version) == ["v2"])
        #expect(rows.first?.by == "operator")
        #expect(rows.first?.slides == ["costs"])
        let preview = try await client.deckVersion("example", slug: "ledger-board", version: "v2")
        #expect(preview.images[Self.imagePath]?.data == "data:image/png;base64,abc=")
        #expect(server.requests.last?.query("version") == "v2")
        let store = ArtifactsStore(client: client, instance: "example")
        await store.load("ledger-board")
        do {
            _ = try await store.restoreDeck(slug: "ledger-board", version: "v2", slide: "costs", live: "v1")
            Issue.record("Expected a changed response")
        } catch APIError.server(let status, let error) {
            #expect(status == 409)
            #expect(error.code == "changed")
            #expect(error.message == "The current deck has changed.")
        }
        #expect(server.requests.last?.json as? [String: String] == [
            "slug": "ledger-board", "version": "v2", "slide": "costs", "live": "v1"
        ])
        #expect(store.open?.version == "v3")
        #expect(try await store.restoreDeck(slug: "ledger-board", version: "v2", slide: nil, live: "v3").version == "v4")
        #expect(server.requests.last?.json as? [String: String] == ["slug": "ledger-board", "version": "v2", "live": "v3"])
        _ = try await client.restoreDeck("example", slug: "ledger-board", version: "v2", slide: nil)
        #expect(server.requests.last?.json as? [String: String] == ["slug": "ledger-board", "version": "v2"])
        let accounts = try await client.deckGoogleAccounts("example")
        #expect(accounts.first?.alias == "work")
        #expect(accounts.first?.ready == true)
        let pptx = Data(repeating: 42, count: 2_000_000)
        let url = try await client.exportDeckToGoogle("example", slug: "ledger-board", account: "work", title: "Board", data: pptx)
        #expect(url.absoluteString == "https://docs.google.com/presentation/d/example/edit")
        let upload = try #require(server.requests.last)
        #expect(upload.header("Content-Type") == "application/json")
        #expect(upload.json as? [String: String] == [
            "slug": "ledger-board", "account": "work", "title": "Board", "data": pptx.base64EncodedString()
        ])
    }

    @Test func lookingSurvivesTheOutboxAndIsSentInEveryMode() async throws {
        let looking = DeckLooking(slug: "ledger-board", slide: "costs",
                                  selected: [.init(el: "0/1", kind: "table", label: "Q1")])
        let context = try JSONSerialization.jsonObject(with: SHAFTJSON.encoder().encode(looking))
        var titled = try #require(context as? [String: Any])
        titled["title"] = "Quarterly costs"
        let titledLooking = try SHAFTJSON.decoder().decode(DeckLooking.self, from: Self.data(titled))
        let server = StubServer { _ in .json(200, #"{"said":"sent","chat":"from","file":null}"#) }
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let outbox = try Outbox(directory: directory)
        for mode in SendMode.allCases {
            var message = OutgoingMessage(text: "Check this", mode: mode)
            message.looking = titledLooking
            try outbox.enqueue(message, to: "example")
        }
        let loaded = try Outbox(directory: directory, sender: server.client)
        #expect(loaded.entries.map(\.looking) == SendMode.allCases.map { _ in titledLooking })
        for entry in loaded.entries { _ = await loaded.retry(entry.mid) }
        let forms = try server.requests.map { request in
            try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
        }
        #expect(Set(forms.compactMap { $0.field("mode") }) == Set(SendMode.allCases.map(\.rawValue)))
        for form in forms {
            let context = try #require(form.field("looking"))
            let object = try #require(JSONSerialization.jsonObject(with: Data(context.utf8)) as? [String: Any])
            #expect(Set(object.keys) == ["slug", "slide", "selected"])
            #expect(object["slug"] as? String == "ledger-board")
            #expect(object["slide"] as? String == "costs")
            #expect(object["selected"] as? [[String: String]] == [["el": "0/1", "kind": "table", "label": "Q1"]])
        }
        var feed = try Self.fixture("idle")
        let items = try #require(feed["items"] as? [[String: Any]])
        let user = try #require(items.first { $0["type"] as? String == "user" })
        var single = user
        single["looking"] = titled
        var combined = user
        combined["looking"] = [context, context]
        feed["items"] = [user, single, combined]
        let payload = try Self.data(feed)
        let feedServer = StubServer { _ in .data(payload) }
        guard case .value(let answer, _) = try await feedServer.client.feed("example") else {
            Issue.record("Expected a complete feed")
            return
        }
        let stored = (answer.content?.items ?? []).compactMap { item -> UserItem? in
            if case .user(let user) = item { return user }
            return nil
        }
        #expect(stored.map { $0.looking?.contexts.map(\.slide) } == [nil, ["costs"], ["costs", "costs"]])
        #expect(stored.map { $0.looking?.contexts.map(\.title) } == [nil, ["Quarterly costs"], [nil, nil]])
        #expect(stored.last?.looking?.contexts == [looking, looking])
    }

    nonisolated private static func list(_ version: String, _ revision: String) -> String {
        """
        {"dir":"notes/artifacts","artifacts":[{"slug":"ledger-board","title":"Board","kind":"deck",
        "mtime":"2026-11-28T18:00:00+01:00","bytes":10,"version":"\(version)","problems":[],"comments_rev":"\(revision)"}]}
        """
    }

    nonisolated private static func state(_ version: String) -> String {
        """
        {"slug":"ledger-board","title":"Board","version":"\(version)","sha":"manifest","size":"16:9","css":"",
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

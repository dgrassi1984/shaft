import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct PinnedCardTests {
    private static let stamp = "2026-12-10T12:00:00+01:00"

    private func cardJSON(state: String = "active", rev: Int = 1, title: String = "Reading list",
                          body: String = "**Three books**", open: String = "notes/books.md",
                          closedBy: String = "null", closedAt: String = "null") -> String {
        """
        {"id":"books","title":"\(title)","body":"\(body)","open":"\(open)","rev":\(rev),
         "created":"\(Self.stamp)","updated":"\(Self.stamp)","state":"\(state)",
         "closed_by":\(closedBy),"closed_at":\(closedAt)}
        """
    }

    private func feed(cards: String? = nil, version: String = "v1") throws -> Feed {
        let field = cards.map { ",\"cards\":[\($0)]" } ?? ""
        let json = """
        {"instance":"wisp","partial":false,"version":"\(version)","live":"","reply":null,"chat":null,
         "archived":false,"earlier":0,"items":[],"queued":[],"pending_feedback":[],"pending_edits":[],
         "mids":[],"last":null,"can_stop":false,"can_end":false,"can_clear":false\(field)}
        """
        return try SHAFTJSON.decoder().decode(Feed.self, from: Data(json.utf8))
    }

    @Test func fullFeedDecodesCardsAndDefaultsAnOmittedList() throws {
        #expect(try feed().content?.cards == [])
        let content = try #require(feed(cards: cardJSON()).content)
        let card = try #require(content.cards.first)
        #expect(card.id == "books")
        #expect(card.title == "Reading list")
        #expect(card.body == "**Three books**")
        #expect(card.open == "notes/books.md")
        #expect(card.rev == 1)
        #expect(card.created == Date(timeIntervalSince1970: 1_796_900_400))
        #expect(card.updated == card.created)
        #expect(card.state == "active")
        #expect(card.closedBy == nil)
        #expect(card.closedAt == nil)
    }

    @Test func unknownCardStateAndCloserDoNotBreakTheFeed() throws {
        let json = cardJSON(state: "paused", closedBy: #""automation""#, closedAt: "\"\(Self.stamp)\"")
        let card = try #require(feed(cards: json).content?.cards.first)
        #expect(card.state == "paused")
        #expect(card.closedBy == "automation")
        #expect(card.closedAt == card.updated)
    }

    @Test func quotesKeepTheirWireEncodingWithoutACardAndSendTheCardWhenSet() async throws {
        let quote = Quote(quote: "A passage", answer: "My answer", doc: "books.md")
        let bytes = try SHAFTJSON.encoder().encode(quote)
        #expect(String(decoding: bytes, as: UTF8.self) == #"{"answer":"My answer","doc":"books.md","quote":"A passage"}"#)

        var withCard = quote
        withCard.card = "books"
        let server = StubServer { _ in .json(200, #"{"said":"sent","chat":"from","file":null}"#) }
        _ = try await server.client.send("wisp", OutgoingMessage(text: "", quotes: [withCard], cid: "from"))
        let request = try #require(server.requests.first)
        let form = try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
        let body = try #require(form.field("quotes"))
        let quotes = try #require(JSONSerialization.jsonObject(with: Data(body.utf8)) as? [[String: String]])
        #expect(quotes == [["answer": "My answer", "doc": "books.md", "quote": "A passage", "card": "books"]])
    }

    @Test func closeIsOptimisticAndSurvivesOlderFeedsUntilTheRevisionCatchesUp() async throws {
        let confirmed = cardJSON(state: "closed", rev: 2, closedBy: #""operator""#, closedAt: "\"\(Self.stamp)\"")
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        var held = StubServer.Response.json(200, "{\"card\":\(confirmed)}")
        held.beforeReply = { for await _ in release.stream { break } }
        let response = held
        let server = StubServer { _ in response }
        let folder = try temporaryFolder("card-close")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("wisp", .from)
        chat.apply(.feed(try feed(cards: cardJSON())))
        #expect(chat.activeCards.map(\.id) == ["books"])

        let close = Task { await chat.closeCard("books") }
        try await waitUntil { !server.requests.isEmpty }
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/wisp/card")
        #expect(request.method == "POST")
        #expect(request.json as? [String: String] == ["cid": "from", "id": "books", "op": "close"])
        #expect(chat.activeCards.isEmpty)
        #expect(chat.closedCards.map(\.closedBy) == ["operator"])
        #expect(chat.closedCards.first?.closedAt != nil)

        let stale = try feed(cards: cardJSON(), version: "v2")
        chat.apply(.feed(stale))
        #expect(chat.closedCards.map(\.id) == ["books"])
        release.continuation.finish()
        await close.value
        chat.apply(.feed(stale))
        #expect(chat.closedCards.map(\.rev) == [2])
        #expect(chat.closedCards.first?.closedAt == Date(timeIntervalSince1970: 1_796_900_400))

        chat.apply(.feed(try feed(cards: confirmed, version: "v3")))
        #expect(chat.closedCards.map(\.rev) == [2])
        chat.apply(.feed(try feed(cards: cardJSON(rev: 3), version: "v4")))
        #expect(chat.activeCards.map(\.rev) == [3])
        #expect(chat.closedCards.isEmpty)
    }

    @Test func refusedReopenRollsBackToTheLatestFeedAndShowsTheServerError() async throws {
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        var held = StubServer.Response.json(409, #"{"error":{"code":"refused","message":"Four cards are already active."}}"#)
        held.beforeReply = { for await _ in release.stream { break } }
        let response = held
        let server = StubServer { _ in response }
        let folder = try temporaryFolder("card-reopen")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("wisp", .thread("web-books"))
        chat.apply(.feed(try feed(cards: cardJSON(state: "closed", closedBy: #""instance""#))))

        let reopen = Task { await chat.reopenCard("books") }
        try await waitUntil { !server.requests.isEmpty }
        #expect(server.requests.first?.json as? [String: String] == ["cid": "web-books", "id": "books", "op": "reopen"])
        #expect(chat.activeCards.map(\.id) == ["books"])
        #expect(chat.closedCards.isEmpty)

        chat.apply(.feed(try feed(cards: cardJSON(state: "closed", rev: 2, title: "Updated list",
                                                 closedBy: #""instance""#), version: "v2")))
        #expect(chat.activeCards.map(\.title) == ["Updated list"])
        release.continuation.finish()
        await reopen.value
        #expect(chat.activeCards.isEmpty)
        #expect(chat.closedCards.map(\.title) == ["Updated list"])
        #expect(chat.closedCards.map(\.closedBy) == ["instance"])
        #expect(chat.actionError?.status == 409)
        #expect(chat.actionError?.message == "Four cards are already active.")
    }

    @Test func artifactSendsOnceAndSurvivesOlderFeedsWithoutAnOptimisticChange() async throws {
        let target = "notes/artifacts/reading-list"
        let body = "This card is now an artifact."
        let confirmed = cardJSON(rev: 2, body: body, open: target)
        let response = StubServer.Response.json(200, "{\"card\":\(confirmed)}")
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        var held = response
        held.beforeReply = { for await _ in release.stream { break } }
        let heldResponse = held
        let server = StubServer { _ in heldResponse }
        let folder = try temporaryFolder("card-artifact")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("wisp", .from)
        let original = cardJSON(open: "")
        chat.apply(.feed(try feed(cards: original)))
        let before = chat.activeCards

        let make = Task { await chat.makeCardArtifact("books") }
        try await waitUntil { !server.requests.isEmpty }
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/wisp/card")
        #expect(request.method == "POST")
        #expect(request.json as? [String: String] == ["cid": "from", "id": "books", "op": "artifact"])
        #expect(chat.activeCards == before)

        server.setAnswer { _ in response }
        let duplicate = await chat.makeCardArtifact("books")
        #expect(duplicate == nil)
        #expect(server.requests.count == 1)

        release.continuation.finish()
        let result = await make.value
        let artifact = try #require(result)
        #expect(artifact.rev == 2)
        #expect(artifact.open == target)
        #expect(artifact.body == body)
        chat.apply(.feed(try feed(cards: original, version: "v2")))
        #expect(chat.activeCards == [artifact])
    }

    @Test func refusedArtifactLeavesTheCardAndShowsTheServerError() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"refused","message":"The card cannot become an artifact."}}"#) }
        let folder = try temporaryFolder("card-artifact-refused")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("wisp", .thread("web-books"))
        chat.apply(.feed(try feed(cards: cardJSON(open: ""))))
        let before = chat.activeCards

        let artifact = await chat.makeCardArtifact("books")
        #expect(artifact == nil)
        #expect(chat.activeCards == before)
        #expect(chat.actionError?.status == 409)
        #expect(chat.actionError?.message == "The card cannot become an artifact.")
    }

    @Test func oldDraftLoadsAndACardQuoteSurvivesReload() throws {
        let server = StubServer { _ in .notModified }
        let folder = try temporaryFolder("card-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try StoresTests().makeStore(server, folder: folder)
        try FileManager.default.createDirectory(at: store.drafts.directory, withIntermediateDirectories: true)
        let old = #"{"text":"draft","quotes":[{"quote":"old","answer":"","doc":""}],"attachments":[]}"#
        try Data(old.utf8).write(to: store.drafts.directory.appending(path: "wisp@from.json"))

        let chat = store.chat("wisp", .from)
        #expect(chat.draft.text == "draft")
        #expect(chat.draft.quotes == [Quote(quote: "old")])
        #expect(chat.addQuote("A passage", card: "books") == 1)
        let loaded = try store.drafts.load("wisp", cid: "from")
        #expect(loaded.quotes.map(\.quote) == ["old", "A passage"])
        #expect(loaded.quotes.map(\.card) == [nil, "books"])
    }
}

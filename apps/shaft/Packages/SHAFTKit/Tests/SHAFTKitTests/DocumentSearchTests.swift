import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct DocumentSearchTests {
    nonisolated private static let answer = #"""
    {"q":"A+B perché","results":[{"instance":"example","path":"Plans/page.md","title":"A page",
    "mtime":"2026-12-20T12:00:00Z","sha":"sha1","matches":9,"passages":[
    {"before":"Read ","match":"A+B perché","after":" here.","occurrence":2,"extra":true}]}],"total":88,"skipped":4}
    """#

    @Test func readsThePairedSearchRouteAndDecodesLiteralPassages() async throws {
        let server = StubServer { _ in .json(200, Self.answer) }
        let response = try await server.client.searchDocs("A+B perché")
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/search/docs")
        #expect(request.method == "GET")
        #expect(request.query("q") == "A+B perché")
        #expect(request.query("archive") == "1")
        #expect(request.query("limit") == nil)
        #expect(request.header("Authorization") == server.credential.bearer)
        #expect(response.q == "A+B perché" && response.total == 88 && response.skipped == 4)
        let hit = try #require(response.results.first)
        #expect(hit.archive == nil)
        #expect(hit.id == "example/doc:Plans/page.md" && hit.folder == "Plans")
        #expect(hit.title == "A page" && hit.pin.title == hit.title && hit.pin.version == "sha1")
        #expect(hit.mtime == SHAFTJSON.parseStamp("2026-12-20T12:00:00Z"))
        #expect(hit.matches == 9)
        #expect(hit.passages == [DocumentSearchPassage(before: "Read ", match: "A+B perché", after: " here.", occurrence: 2)])
        let data = try SHAFTJSON.encoder().encode(response)
        #expect(try SHAFTJSON.decoder().decode(DocumentSearchResponse.self, from: data) == response)
    }

    @Test func archivedAndLiveHitsForTheSameDocumentHaveDistinctIDs() throws {
        let json = #"""
        {"q":"text","total":2,"results":[
        {"instance":"example","path":"Plans/page.md","mtime":"2026-12-20T12:00:00Z","matches":1,"passages":[]},
        {"instance":"example","path":"Plans/page.md","mtime":"2026-12-20T12:00:00Z","matches":1,"passages":[],"archive":"doc_example"}]}
        """#
        let response = try SHAFTJSON.decoder().decode(DocumentSearchResponse.self, from: Data(json.utf8))
        let live = try #require(response.results.first)
        let archived = try #require(response.results.last)
        #expect(live.pin.id == archived.pin.id)
        #expect(live.id == live.pin.id)
        #expect(archived.archive == "doc_example")
        #expect(archived.id == "doc_example")
        #expect(live.id != archived.id)
    }

    @Test func absentPresentationFieldsUseSiblingDefaults() throws {
        let json = #"""
        {"q":"text","total":1,"results":[{"instance":"example","path":"Plans/page.md","mtime":"2026-12-20T12:00:00Z",
        "matches":1,"passages":[{"match":"TEXT","occurrence":0}]}]}
        """#
        let response = try SHAFTJSON.decoder().decode(DocumentSearchResponse.self, from: Data(json.utf8))
        let hit = try #require(response.results.first)
        #expect(response.skipped == 0 && hit.title == "page.md" && hit.sha == "")
        #expect(hit.passages == [DocumentSearchPassage(before: "", match: "TEXT", after: "", occurrence: 0)])
    }

    @Test func debounceCancelsPriorTextAndIgnoresShortQueries() async throws {
        let delays = AsyncStream<(Duration, CheckedContinuation<Void, Never>)>.makeStream()
        let server = StubServer { _ in .json(200, Self.answer) }
        let client = server.client
        let store = DocumentSearchStore(delay: { duration in
            await withCheckedContinuation { pause in
                _ = delays.continuation.yield((duration, pause))
            }
        }, search: { try await client.searchDocs($0, instance: $1) })
        var asked = delays.stream.makeAsyncIterator()
        #expect(store.update(" a ") == nil)
        let first = try #require(store.update(" A+ "))
        let (firstDuration, firstDelay) = try #require(await asked.next())
        #expect(firstDuration == .milliseconds(250))
        #expect(store.state == .searching && server.requests.isEmpty)
        let second = try #require(store.update("  A+B perché  "))
        firstDelay.resume()
        await first.value
        #expect(first.isCancelled)
        let (secondDuration, secondDelay) = try #require(await asked.next())
        #expect(secondDuration == .milliseconds(250))
        #expect(server.requests.isEmpty)
        secondDelay.resume()
        await second.value
        #expect(server.requests.map { $0.query("q") } == ["A+B perché"])
        #expect(store.query == "A+B perché")
    }

    @Test func lateAnswersCannotReplaceNewerResultsOrAnEmptyQuery() async throws {
        let held = AsyncStream<CheckedContinuation<Void, Never>>.makeStream()
        let store = DocumentSearchStore(delay: { _ in }, search: { query, _ in
            if query != "newer" {
                await withCheckedContinuation { pause in
                    _ = held.continuation.yield(pause)
                }
            }
            return DocumentSearchResponse(q: query, results: [], total: 0, skipped: 0)
        })
        var started = held.stream.makeAsyncIterator()
        let first = try #require(store.update("earlier"))
        let earlier = try #require(await started.next())
        let second = try #require(store.update("newer"))
        await second.value
        let expected = DocumentSearchStore.State.results(.init(q: "newer", results: [], total: 0, skipped: 0))
        #expect(store.state == expected)
        earlier.resume()
        await first.value
        #expect(store.state == expected)
        let third = try #require(store.update("cleared"))
        #expect(store.state == .searching)
        let cleared = try #require(await started.next())
        store.update(" \n")
        cleared.resume()
        await third.value
        #expect(third.isCancelled && store.state == .idle)
    }

    @Test func anotherInstanceIsAskedAgainAndOlderResultsAreOnlyHeldWhileTheSameScopeIsSearched() async throws {
        let server = StubServer { _ in .json(200, Self.answer) }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        await store.update("first")?.value
        let next = try #require(store.update("second"))
        #expect(store.state == .searching && store.previous?.total == 88)
        await next.value
        #expect(store.previous == nil)
        let narrowed = try #require(store.update("second", instance: "example"))
        #expect(store.state == .searching && store.previous == nil)
        await narrowed.value
        #expect(server.requests.map { $0.query("instance") } == [nil, nil, "example"])
        #expect(server.requests.map { $0.query("archive") } == ["1", "1", "1"])
    }

    @Test func anInstanceDeletedMeanwhileDoesNotTurnTheSearchOff() async throws {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"no_instance","message":"There is no instance example."}}"#) }
        let client = server.client
        let store = DocumentSearchStore(client: client)
        await store.update("first", instance: "example")?.value
        #expect(store.state == .failed && !client.documentSearchUnavailable)
    }

    @Test func missingRouteStaysUnsupportedForTheClient() async throws {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"not_found","message":"Missing"}}"#) }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        let request = try #require(store.update("first"))
        await request.value
        #expect(store.state == .unsupported)
        #expect(store.update("second") == nil && store.retry() == nil)
        let reopened = DocumentSearchStore(client: client)
        #expect(reopened.state == .unsupported && reopened.update("third") == nil)
        await #expect(throws: APIError.http(status: 404, body: "")) { try await client.searchDocs("fourth") }
        #expect(server.requests.count == 1)
    }

    /// A document deleted since stayed among the results until the words changed: only the list was read again.
    @Test func refreshReplacesTheResultsInPlaceAndARefusalKeepsThem() async throws {
        let server = StubServer { _ in .json(200, Self.answer) }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        await store.refresh()
        #expect(server.requests.isEmpty)
        await store.update("first", instance: "example")?.value
        let shown = store.state
        server.setAnswer { _ in .json(503, "{}") }
        await store.refresh()
        #expect(store.state == shown)
        server.setAnswer { _ in .json(200, #"{"q":"first","results":[],"total":0,"skipped":0}"#) }
        await store.refresh()
        #expect(store.state == .results(.init(q: "first", results: [], total: 0, skipped: 0)))
        #expect(server.requests.map { $0.query("instance") } == ["example", "example", "example"])
    }

    /// SwiftUI cancels a pull on the list once the list draws again: the text search was then never asked.
    @Test func refreshGoesOnWhenThePullThatAskedIsCancelled() async throws {
        let server = StubServer { _ in .json(200, Self.answer) }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        await store.update("first")?.value
        server.setAnswer { _ in .json(200, #"{"q":"first","results":[],"total":0,"skipped":0}"#) }
        let pull = Task { await store.refresh() }
        pull.cancel()
        await pull.value
        #expect(store.state == .results(.init(q: "first", results: [], total: 0, skipped: 0)))
    }

    @Test func aTextOverTheServersLimitIsNeverSent() async throws {
        let server = StubServer { _ in .json(200, Self.answer) }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        #expect(store.update(String(repeating: "e\u{301}", count: 101)) == nil)      // 101 letters, 202 code points
        #expect(store.state == .tooLong && store.retry() == nil)
        await store.refresh()
        #expect(server.requests.isEmpty)
        await store.update(String(repeating: "a", count: 200))?.value
        #expect(server.requests.count == 1)
    }

    @Test func retryAsksForTheFailedQueryAgain() async throws {
        let server = StubServer { _ in .json(503, "{}") }
        let client = server.client
        let store = DocumentSearchStore(delay: { _ in }, search: { try await client.searchDocs($0, instance: $1) })
        let request = try #require(store.update("A+B perché"))
        await request.value
        #expect(store.state == .failed)
        server.setAnswer { _ in .json(200, Self.answer) }
        let retry = try #require(store.retry())
        await retry.value
        let response = try SHAFTJSON.decoder().decode(DocumentSearchResponse.self, from: Data(Self.answer.utf8))
        #expect(store.state == .results(response))
        #expect(server.requests.map { $0.query("q") } == ["A+B perché", "A+B perché"])
    }

    @Test func onlyTheMatchingPinTakesTheLatestLandingOnce() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, "{}") }
        let instances = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                       drafts: DraftStore(directory: folder.appending(path: "drafts")))
        let first = SidebarPin(instance: "example", document: "page.md")
        let second = SidebarPin(instance: "other", document: "page.md")
        let passage = DocumentSearchPassage(before: "", match: "text", after: "", occurrence: 0)
        instances.documentSearchLanding = .init(pinID: first.id, passage: passage)
        #expect(instances.takeDocumentSearchLanding(for: second.id) == nil)
        #expect(instances.documentSearchLanding?.pinID == first.id)
        instances.documentSearchLanding = .init(pinID: second.id, passage: passage)
        #expect(instances.takeDocumentSearchLanding(for: first.id) == nil)
        #expect(instances.takeDocumentSearchLanding(for: second.id) == passage)
        #expect(instances.takeDocumentSearchLanding(for: second.id) == nil)
        let search = DocumentSearchReturn(query: "text", instance: "other", filter: .documents)
        instances.documentSearchReturn = search
        #expect(instances.takeDocumentSearchReturn() == search)
        #expect(instances.takeDocumentSearchReturn() == nil)
    }
}

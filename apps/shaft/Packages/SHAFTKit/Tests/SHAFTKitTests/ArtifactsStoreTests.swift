import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct ArtifactsStoreTests {
    nonisolated private static let list = #"{"dir":"notes/artifacts","artifacts":[{"slug":"board","title":"Board","mtime":"2026-11-28T18:00:00+01:00","bytes":10,"version":"v1","problems":[]}]}"#
    nonisolated private static let page = #"{"slug":"board","title":"Board","version":"v1","problems":[],"html":"<p>x</p>"}"#
    nonisolated private static let empty = #"{"dir":"notes/artifacts","can_delete":true,"artifacts":[]}"#

    @Test func pinnedFollowWaitsForAnExplicitLoadAfterNotFound() async {
        let route = "/app/v1/artifacts/wisp/page"
        let server = StubServer { request in
            if request.path == route { return .json(404, "{}") }
            return .json(200, Self.list)
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        for _ in 0..<3 { await store.followPinned("board") }
        #expect(store.error?.status == 404)
        #expect(server.requests.filter { $0.path == route }.count == 1)

        server.setAnswer { _ in .json(200, Self.page) }
        await store.load("board")
        #expect(store.open?.version == "v1")
        #expect(store.error == nil)
        #expect(server.requests.filter { $0.path == route }.count == 2)

        server.setAnswer { request in
            let body = request.path == route ? Self.page : Self.list
            return .json(200, body.replacingOccurrences(of: "v1", with: "v2"))
        }
        await store.followPinned("board")
        #expect(store.open?.version == "v2")
        #expect(server.requests.filter { $0.path == route }.count == 3)
    }

    @Test func pinnedFollowRetriesTransportFailures() async {
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        for _ in 0..<3 { await store.followPinned("board") }
        guard case .transport? = store.error else {
            Issue.record("Expected a transport failure")
            return
        }
        #expect(server.requests.map(\.path) == Array(repeating: "/app/v1/artifacts/wisp/page", count: 3))
    }

    @Test func wordMetadataIsOptionalAndSurvivesDiskCache() async throws {
        let decoder = SHAFTJSON.decoder()
        let encoder = SHAFTJSON.encoder()
        let list = try decoder.decode(ArtifactsList.self, from: Data(Self.list.utf8))
        let page = try decoder.decode(ArtifactPage.self, from: Data(Self.page.utf8))
        #expect(list.artifacts.first?.word == nil)
        #expect(page.word == nil)

        let wordList = try decoder.decode(ArtifactsList.self, from: Data(
            Self.list.replacingOccurrences(of: #""title":"Board""#, with: #""title":"Plan","word":"Plan.docx""#).utf8))
        let wordPage = try decoder.decode(ArtifactPage.self, from: Data(
            Self.page.replacingOccurrences(of: #""title":"Board""#, with: #""title":"Plan","word":"Plan.docx""#).utf8))
        #expect(wordList.artifacts.first?.word == "Plan.docx")
        #expect(wordPage.word == "Plan.docx")
        let folder = try temporaryFolder("word-artifact-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        await cache.store(try encoder.encode(wordList), etag: "v1", for: "list")
        await cache.store(try encoder.encode(wordPage), etag: nil, for: "page")
        let reopened = ResponseCache(directory: folder)
        let cachedList = await reopened.decoded("list", as: ArtifactsList.self)
        let cachedPage = await reopened.decoded("page", as: ArtifactPage.self)
        #expect(cachedList?.value.artifacts.first?.word == "Plan.docx")
        #expect(cachedList?.value.artifacts.first?.kind == "page")
        #expect(cachedPage?.value == wordPage)
    }

    @Test func wordArtifactRequestsKeepTheAttachmentAndDownloadOptions() async throws {
        let original = Data([0x50, 0x4b, 0x00, 0xff])
        let annotated = original + Data([1])
        let server = StubServer { request in
            if request.method == "POST" {
                return .json(200, #"{"slug":"plan","title":"Plan"}"#)
            }
            let comments = request.query("comments") == "1"
            return .init(status: 200, headers: [
                "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "Content-Disposition": comments ? "attachment; filename=\"Plan (comments).docx\""
                                                : "attachment; filename=\"Plan.docx\"",
                "X-Shaft-Unplaced": comments ? "2" : "0",
            ], body: comments ? annotated : original)
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        let attachment = "/app/v1/file/chat/cid/3/0"
        let answer = try await store.openWord(attachment: attachment)
        #expect(answer.slug == "plan")
        #expect(answer.title == "Plan")
        let plain = try await store.downloadWord(slug: answer.slug, comments: false)
        let comments = try await store.downloadWord(slug: answer.slug, comments: true)
        #expect(plain.file.data == original)
        #expect(plain.file.filename == "Plan.docx")
        #expect(plain.unplaced == 0)
        #expect(comments.file.data == annotated)
        #expect(comments.file.filename == "Plan (comments).docx")
        #expect(comments.unplaced == 2)

        let requests = server.requests
        try #require(requests.count == 3)
        #expect(requests.allSatisfy { $0.path == "/app/v1/artifacts/example/word" })
        #expect(requests[0].method == "POST")
        #expect(requests[0].json as? [String: String] == ["attachment": attachment])
        #expect(requests[1].method == "GET")
        #expect(requests[1].query("slug") == "plan")
        #expect(requests[1].query("comments") == nil)
        #expect(requests[2].method == "GET")
        #expect(requests[2].query("slug") == "plan")
        #expect(requests[2].query("comments") == "1")
    }

    @Test func artifactStateClientKeepsJSONText() async throws {
        let server = StubServer { request in
            if request.json?["op"] as? String == "remove" {
                return .json(200, #"{"slug":"board","json":"{}"}"#)
            }
            return .json(200, #"{"slug":"board","json":"{ \"k\": [1, null] }"}"#)
        }
        let value = try await server.client.artifactState("wisp", slug: "board")
        let json = "[1, null]"
        let updated = try await server.client.setArtifactState("wisp", slug: "board", op: "set", key: "k", json: json)
        let removed = try await server.client.setArtifactState("wisp", slug: "board", op: "remove", key: "k", json: nil)
        for response in [value, updated] {
            #expect(response.slug == "board")
            #expect(response.json == #"{ "k": [1, null] }"#)
        }

        #expect(removed.slug == "board")
        #expect(removed.json == "{}")

        let requests = server.requests
        try #require(requests.count == 3)
        #expect(requests.allSatisfy { $0.path == "/app/v1/artifacts/wisp/state" })
        #expect(requests[0].method == "GET")
        #expect(requests[0].query("slug") == "board")
        #expect(requests[0].body.isEmpty)
        #expect(requests[1].method == "POST")
        #expect(requests[1].json as? [String: String] == ["slug": "board", "op": "set", "key": "k", "json": json])
        #expect(requests[2].method == "POST")
        #expect(requests[2].json as? [String: String] == ["slug": "board", "op": "remove", "key": "k"])
    }

    nonisolated private static let localPlaces = """
        {"slug":"board","version":"v1","places":{
          "c1":{"how":"rewritten","exact":"Local text","prefix":"","suffix":"","start":2},
          "c2":null
        }}
        """

    nonisolated private static func pageWithPlaces(version: String, revision: String, quote: String) -> String {
        let threads = (1...3).map { id in
            """
            {"id":"c\(id)","doc":"notes/artifacts/board/","by":"operator","created":"2026-11-28T18:00:00+01:00",
             "state":"open","doc_changed":true,"posts":[],"unsectioned":[],
             "anchor":{"exact":"Text","prefix":"","suffix":"","start":1},
             "place":{"how":"same","exact":"\(quote) \(id)","prefix":"","suffix":"","start":3}}
            """
        }.joined(separator: ",")
        return """
            {"slug":"board","title":"Board","version":"\(version)","problems":[],"html":"<p>Text</p>",
             "comments_rev":"\(revision)","threads":[\(threads)]}
            """
    }

    @Test func artifactPlacesWireKeepsPairsAndExplicitNulls() async throws {
        let server = StubServer { _ in .json(200, Self.localPlaces) }
        let answer = try await server.client.artifactPlaces("example", slug: "board", version: "v1", text: "\nPlan",
                                                            marks: [PageMark(offset: 0, kind: "h1")])
        #expect(answer.slug == "board")
        #expect(answer.version == "v1")
        #expect((answer.places["c1"] ?? nil)?.exact == "Local text")
        #expect(answer.places.keys.contains("c2"))
        let missing = try #require(answer.places["c2"])
        #expect(missing == nil)
        #expect(answer.places["c3"] == nil)
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/artifacts/example/places")
        #expect(request.json?["slug"] as? String == "board")
        #expect(request.json?["version"] as? String == "v1")
        #expect(request.json?["text"] as? String == "\nPlan")
        let marks = try #require(request.json?["marks"] as? [[Any]])
        try #require(marks.count == 1 && marks[0].count == 2)
        #expect(marks[0][0] as? Int == 0)
        #expect(marks[0][1] as? String == "h1")
    }

    @Test func localPlacesSurviveCommentRefreshUntilTheVersionChanges() async {
        let phase = Atomic(0)
        let server = StubServer { request in
            let step = phase.load(ordering: .relaxed)
            let version = step == 2 ? "v2" : "v1"
            let revision = "r\(step)"
            switch request.path {
            case "/app/v1/artifacts/example":
                return .json(200, Self.list.replacingOccurrences(of: #""version":"v1""#,
                    with: #""version":"\#(version)","comments_rev":"\#(revision)""#))
            case "/app/v1/artifacts/example/page":
                return .json(200, Self.pageWithPlaces(version: version, revision: revision, quote: "Server \(step)"))
            default:
                return .json(200, Self.localPlaces)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        func found(_ how: String, _ exact: String, start: Int) -> CommentThread.Placement {
            .found(CommentPlace(how: how, exact: exact, prefix: "", suffix: "", start: start))
        }
        await store.refresh()
        await store.load("board")
        #expect(await store.reportPlaces(slug: "board", version: "v1", text: "Local text", marks: []))
        #expect(store.open?.threads.map(\.place) == [
            found("rewritten", "Local text", start: 2), .missing, found("same", "Server 0 3", start: 3)
        ])
        await store.follow()
        #expect(server.requests.filter { $0.path.hasSuffix("/page") }.count == 1)

        phase.store(1, ordering: .relaxed)
        await store.follow()
        #expect(store.open?.commentsRev == "r1")
        #expect(store.open?.threads.map(\.place) == [
            found("rewritten", "Local text", start: 2), .missing, found("same", "Server 1 3", start: 3)
        ])
        phase.store(2, ordering: .relaxed)
        await store.follow()
        #expect(store.open?.version == "v2")
        #expect(store.open?.threads.map(\.place) == (1...3).map { found("same", "Server 2 \($0)", start: 3) })
        #expect(!(await store.reportPlaces(slug: "board", version: "v1", text: "Older text", marks: [])))
        #expect(server.requests.filter { $0.path.hasSuffix("/places") }.count == 1)
    }

    @Test(arguments: [404, 409])
    func refusedPlaceReportsAreSilent(_ status: Int) async {
        let code = status == 404 ? "not_found" : "stale"
        let server = StubServer { request in
            if request.path.hasSuffix("/places") {
                return .json(status, #"{"error":{"code":"\#(code)","message":"Page unavailable."}}"#)
            }
            return .json(200, Self.pageWithPlaces(version: "v1", revision: "r0", quote: "Server"))
        }
        let store = ArtifactsStore(client: server.client, instance: "example")
        await store.load("board")
        let before = store.open
        #expect(!(await store.reportPlaces(slug: "board", version: "v1", text: "Text", marks: [])))
        #expect(store.open == before)
        #expect(store.error == nil)
        #expect(store.stale == nil)
        #expect(server.requests.map(\.method) == ["GET", "POST"])
    }

    @Test func deletionCapabilityIsOptIn() throws {
        let decoder = SHAFTJSON.decoder()
        #expect(try !decoder.decode(ArtifactsList.self, from: Data(Self.list.utf8)).canDelete)
        #expect(try decoder.decode(ArtifactsList.self, from: Data(Self.empty.utf8)).canDelete)
    }

    @Test func renameCapabilityIsOptIn() throws {
        let decoder = SHAFTJSON.decoder()
        let enabled = #"{"dir":"notes/artifacts","can_rename":true,"artifacts":[]}"#
        #expect(try !decoder.decode(ArtifactsList.self, from: Data(Self.list.utf8)).canRename)
        #expect(try decoder.decode(ArtifactsList.self, from: Data(enabled.utf8)).canRename)
    }

    @Test func aMissingArtifactRenameKeepsItsTitle() async {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, Self.list)
            case "/app/v1/artifacts/wisp/page": return .json(200, Self.page)
            default: return .json(404, #"{"error":"not_found","message":"Artifact not found."}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")

        #expect(!(await store.rename("board", title: "Plan")))
        #expect(store.error?.status == 404)
        #expect(store.list?.artifacts.first?.title == "Board")
        #expect(store.open?.title == "Board")
    }

    @Test func deletionClosesThePageAndAdoptsPinsDespiteOlderPolls() async throws {
        let folder = try temporaryFolder("artifact-deletion")
        defer { try? FileManager.default.removeItem(at: folder) }
        let board = #"{"instances":[],"badge":0,"pins":[{"instance":"wisp","slug":"board","title":"Board","version":"v1"}]}"#
        let releaseList = AsyncStream<Void>.makeStream()
        let releasePins = AsyncStream<Void>.makeStream()
        defer {
            releaseList.continuation.finish()
            releasePins.continuation.finish()
        }
        let hold = Atomic(false)
        let pending = Atomic(0)
        let server = StubServer { request in
            let body: String
            switch request.path {
            case "/app/v1/artifacts/wisp": body = Self.list
            case "/app/v1/instances": body = board
            case "/app/v1/artifacts/wisp/page": return .json(200, Self.page)
            case "/app/v1/artifacts/wisp/delete":
                return .json(200, #"{"said":"deleted","pins":[{"instance":"wisp","slug":"plan","title":"Plan","version":"v2"}]}"#)
            default: return .json(404, "{}")
            }
            var response = StubServer.Response.json(200, body)
            if hold.load(ordering: .relaxed) {
                let release = request.path == "/app/v1/instances" ? releasePins.stream : releaseList.stream
                response.beforeReply = {
                    _ = pending.wrappingAdd(1, ordering: .relaxed)
                    for await _ in release { break }
                }
            }
            return response
        }
        let instances = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                       drafts: DraftStore(directory: folder))
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await instances.refresh()
        await store.refresh()
        await store.load("board")
        try #require(instances.isPinned("wisp", slug: "board"))
        try #require(store.open?.slug == "board")

        hold.store(true, ordering: .relaxed)
        let listPoll = Task { await store.follow() }
        let pinsPoll = Task { await instances.refresh() }
        try #require(await eventually { pending.load(ordering: .relaxed) >= 2 })
        try #require(pending.load(ordering: .relaxed) == 2)

        #expect(await store.delete("board", updating: instances))
        #expect(store.list?.artifacts.isEmpty == true)
        #expect(store.open == nil)
        #expect(instances.pins == [SidebarPin(instance: "wisp", slug: "plan", title: "Plan", version: "v2")])
        let request = try #require(server.requests.last)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/artifacts/wisp/delete")
        #expect(request.json as? [String: String] == ["slug": "board"])
        releaseList.continuation.finish()
        releasePins.continuation.finish()
        await listPoll.value
        await pinsPoll.value
        #expect(store.list?.artifacts.isEmpty == true)
        #expect(instances.pins.map(\.slug) == ["plan"])
    }

    @Test func aMissingArtifactCountsAsDeletedAndRefreshesTheList() async throws {
        let deleted = Atomic(false)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, deleted.load(ordering: .relaxed) ? Self.empty : Self.list)
            case "/app/v1/artifacts/wisp/page": return .json(200, Self.page)
            default:
                deleted.store(true, ordering: .relaxed)
                return .json(404, #"{"error":{"code":"not_found","message":"Already gone."}}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        #expect(await store.delete("board"))
        #expect(store.open == nil)
        #expect(store.list?.artifacts.isEmpty == true)
        #expect(store.error == nil)
        #expect(await eventually { store.list?.canDelete == true })
    }

    @Test func aRefusedDeletionKeepsTheListAndPage() async {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, Self.list)
            case "/app/v1/artifacts/wisp/page": return .json(200, Self.page)
            default: return .json(409, #"{"error":{"code":"refused","message":"Cannot delete this artifact."}}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        #expect(!(await store.delete("board")))
        #expect(store.open?.slug == "board")
        #expect(store.list?.artifacts.map(\.slug) == ["board"])
        #expect(store.error?.status == 409)
        #expect(store.error?.message == "Cannot delete this artifact.")
    }

    /// Bug (UX review 2026-11-29): an artifact whose page failed to load once (offline, a 500) stayed blank with the
    /// error for good: `follow()` only reloaded an artifact already open, never one that had failed.
    @Test func followRetriesAnArtifactThatFailedToLoad() async throws {
        let pageUp = Atomic<Bool>(false)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, Self.list)
            case "/app/v1/artifacts/wisp/page":
                return pageUp.load(ordering: .relaxed) ? .json(200, Self.page) : .json(500, #"{"error":"internal","message":"down"}"#)
            default: return .json(404, #"{"error":"not_found","message":"no"}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        #expect(store.open == nil)
        #expect(store.error != nil)
        pageUp.store(true, ordering: .relaxed)
        await store.follow()
        #expect(store.open?.slug == "board")
        #expect(store.error == nil)
    }

    @Test func followLoadsNothingWhenNoArtifactWasAskedFor() async throws {
        let server = StubServer { request in
            request.path == "/app/v1/artifacts/wisp" ? .json(200, Self.list) : .json(500, #"{"error":"internal","message":"x"}"#)
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.follow()
        #expect(store.open == nil)
        #expect(!server.requests.contains { $0.path.hasSuffix("/page") })
    }

    /// Review of the fix above: an artifact gone from the list is said once, never asked for again every 3 s.
    @Test func followNeverRetriesAnArtifactNoLongerListed() async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, #"{"dir":"notes/artifacts","artifacts":[]}"#)
            default: return .json(404, #"{"error":"not_found","message":"no such artifact"}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        await store.follow()
        await store.follow()
        #expect(server.requests.filter { $0.path.hasSuffix("/page") }.count == 1)
        #expect(store.stale != nil)
    }

    /// A failed refresh of a page already shown keeps the page with why it may be old, never an error over it.
    @Test func aFailedReloadOfTheShownPageIsStaleNotAnError() async throws {
        let pageUp = Atomic<Bool>(true)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, Self.list)
            default:
                return pageUp.load(ordering: .relaxed) ? .json(200, Self.page) : .json(500, #"{"error":"internal","message":"down"}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("board")
        pageUp.store(false, ordering: .relaxed)
        await store.load("board")
        #expect(store.open?.slug == "board")
        #expect(store.error == nil)
        #expect(store.stale?.hasPrefix("Not refreshed") == true)
    }

    /// Review of the side panel's artifact switch (2026-12-08): opening another artifact kept the warning said of the
    /// one before ("not there any more"), shown over the new page until the next poll.
    @Test func anotherArtifactDropsTheWarningOfTheOneBefore() async throws {
        let pageUp = Atomic<Bool>(false)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp": return .json(200, Self.list)
            default:
                return pageUp.load(ordering: .relaxed) ? .json(200, Self.page) : .json(404, #"{"error":"not_found","message":"no"}"#)
            }
        }
        let store = ArtifactsStore(client: server.client, instance: "wisp")
        await store.refresh()
        await store.load("gone")
        await store.follow()
        #expect(store.stale != nil)
        pageUp.store(true, ordering: .relaxed)
        await store.load("board")
        #expect(store.open?.slug == "board")
        #expect(store.stale == nil)
    }
}

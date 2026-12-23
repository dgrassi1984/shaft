import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct ArtifactsStoreTests {
    nonisolated private static let list = #"{"dir":"notes/artifacts","artifacts":[{"slug":"board","title":"Board","mtime":"2026-11-28T18:00:00+01:00","bytes":10,"version":"v1","problems":[]}]}"#
    nonisolated private static let page = #"{"slug":"board","title":"Board","version":"v1","problems":[],"html":"<p>x</p>"}"#
    nonisolated private static let empty = #"{"dir":"notes/artifacts","can_delete":true,"artifacts":[]}"#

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
        let deadline = ContinuousClock.now + .seconds(2)
        while pending.load(ordering: .relaxed) < 2, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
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
        let deadline = ContinuousClock.now + .seconds(2)
        while store.list?.canDelete == false, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(store.list?.canDelete == true)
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

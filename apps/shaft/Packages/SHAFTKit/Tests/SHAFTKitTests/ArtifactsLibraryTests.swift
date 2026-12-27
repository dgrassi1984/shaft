import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct ArtifactsLibraryTests {
    nonisolated private static let artifacts = #"""
    {"dir":"notes/artifacts","artifacts":[
      {"slug":"board","title":"Board 10","kind":"report","mtime":"2026-12-19T12:00:00Z","bytes":10,
       "version":"v1","state_rev":"state1","problems":["Missing link"],"open_comments":2,"changed":true},
      {"slug":"slides","title":"Board 2","kind":"deck","mtime":"2026-12-19T12:00:00Z","bytes":20,
       "version":"v2","problems":[],"open_comments":1,"changed":false}]}
    """#
    nonisolated private static let docs = #"""
    {"dir":"notes/docs","max_bytes":262144,"docs":[
      {"path":"Plans/Été/summary.md","title":"Résumé","mtime":"2026-12-20T12:00:00Z","bytes":30,
       "sha":"sha1","too_big":false,"open_comments":3,"in_chat":false,"changed":true},
      {"path":"notes.md","mtime":"2026-12-18T12:00:00Z","bytes":40,
       "sha":"sha2","too_big":false,"open_comments":0,"in_chat":false}]}
    """#
    nonisolated private static let emptyArtifacts = #"{"dir":"notes/artifacts","artifacts":[]}"#
    nonisolated private static let emptyDocs = #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#
    nonisolated private static let artifactFailure = #"{"error":{"code":"internal","message":"Artifacts unavailable."}}"#
    nonisolated private static let docFailure = #"{"error":{"code":"internal","message":"Documents unavailable."}}"#

    private func rows(_ instance: String) throws -> [ArtifactsLibraryItem] {
        let decoder = SHAFTJSON.decoder()
        return ArtifactsLibrary.items(instance: instance,
                                      artifacts: try decoder.decode(ArtifactsList.self, from: Data(Self.artifacts.utf8)),
                                      docs: try decoder.decode(DocsList.self, from: Data(Self.docs.utf8)))
    }

    @Test func itemsMapArtifactsAndDocumentsToTheirPins() throws {
        let items = try rows("example")
        #expect(items.map(\.kind) == [.page, .deck, .document, .document])
        #expect(items.map(\.title) == ["Board 10", "Board 2", "Résumé", "notes.md"])
        #expect(items.map(\.instance) == Array(repeating: "example", count: 4))
        #expect(items.map(\.folder) == ["", "", "Plans/Été", ""])
        #expect(items.map(\.id) == ["example/board", "example/slides", "example/doc:Plans/Été/summary.md", "example/doc:notes.md"])
        #expect(items.map(\.changed) == [true, false, true, false])
        #expect(items.map(\.openComments) == [2, 1, 3, 0])
        #expect(items.map(\.problems) == [["Missing link"], [], [], []])
        #expect(items.map(\.isArtifact) == [true, true, false, false])
        #expect(items.map(\.mtime) == ["2026-12-19T12:00:00Z", "2026-12-19T12:00:00Z",
                                      "2026-12-20T12:00:00Z", "2026-12-18T12:00:00Z"].compactMap(SHAFTJSON.parseStamp))
        #expect(items.map(\.pin.kind) == [.artifact, .artifact, .document, .document])
        #expect(items.map(\.pin.version) == ["v1", "v2", "sha1", "sha2"])
        #expect(items.map(\.stateRev) == ["state1", "", "", ""])
        #expect(items.map(\.thumbnailVersion) == ["v1\nstate1", "v2", "sha1", "sha2"])
        var updated = items[0]
        updated.stateRev = "state2"
        #expect(updated.thumbnailVersion != items[0].thumbnailVersion)
        #expect(updated.pin == items[0].pin && updated.changed == items[0].changed)
        #expect(items.map(\.pin.title) == items.map(\.title))
        #expect(ArtifactsLibrary.items(instance: "example", artifacts: nil, docs: nil).isEmpty)
    }

    @Test func wordArtifactsKeepTheirFilenameAndArtifactPin() throws {
        var list = try SHAFTJSON.decoder().decode(ArtifactsList.self, from: Data(Self.artifacts.utf8))
        list.artifacts[0].word = "Board.docx"
        list.artifacts[0].kind = "page"
        let items = ArtifactsLibrary.items(instance: "example", artifacts: list, docs: nil)
        #expect(items[0].word == "Board.docx")
        #expect(items[0].kind == .page)
        #expect(items[0].isArtifact)
        #expect(items[0].pin.kind == .artifact)
        #expect(items[1].word == nil)
    }

    @Test func mergedOrdersByNewestThenNaturalTitleThenID() throws {
        let merged = try ArtifactsLibrary.merged([rows("second"), rows("first")])
        #expect(merged.map(\.id) == ["first/doc:Plans/Été/summary.md", "second/doc:Plans/Été/summary.md",
                                     "first/slides", "second/slides", "first/board", "second/board",
                                     "first/doc:notes.md", "second/doc:notes.md"])
    }

    @Test func filteredKeepsOrderAndMatchesKindInstanceAndText() throws {
        let items = try rows("Éxample") + rows("other")
        func filtered(_ filter: ArtifactsLibraryFilter = .all, instance: String? = nil, query: String = "") -> [ArtifactsLibraryItem] {
            ArtifactsLibrary.filtered(items, filter: filter, instance: instance, query: query)
        }
        #expect(filtered(.artifacts) == items.filter(\.isArtifact))
        #expect(filtered(.documents) == items.filter { !$0.isArtifact })
        #expect(filtered(instance: "other") == items.filter { $0.instance == "other" })
        #expect(filtered(instance: "missing").isEmpty)
        #expect(filtered(query: " RESUME ").map(\.id) == ["Éxample/doc:Plans/Été/summary.md", "other/doc:Plans/Été/summary.md"])
        #expect(filtered(query: "ete") == filtered(query: "resume"))
        #expect(filtered(query: "EXAMPLE") == filtered(instance: "Éxample"))
        #expect(filtered(query: " \n\t ") == items)
        #expect(filtered(query: "missing").isEmpty)
        #expect(filtered(.artifacts, instance: "other", query: "BOARD 2").map(\.id) == ["other/slides"])
        #expect(filtered(.artifacts, query: "resume").isEmpty)
    }

    @Test func refreshReadsBothListsForEveryInstance() async throws {
        let server = StubServer { request in
            request.path.hasPrefix("/app/v1/artifacts/") ? .json(200, Self.artifacts) : .json(200, Self.docs)
        }
        let store = ArtifactsLibraryStore(client: server.client)
        #expect(!store.loaded && store.items.isEmpty && store.failures.isEmpty)
        await store.refresh(instances: ["second", "first"])
        #expect(store.loaded && store.failures.isEmpty)
        #expect(store.items == (try ArtifactsLibrary.merged([rows("first"), rows("second")])))
        #expect(server.requests.count == 4)
        #expect(server.requests.allSatisfy { $0.method == "GET" })
        #expect(Set(server.requests.map(\.path)) == ["/app/v1/artifacts/first", "/app/v1/artifacts/second",
                                                      "/app/v1/docs/first", "/app/v1/docs/second"])
    }

    @Test func failedListsKeepTheirRowsUntilTheySucceed() async throws {
        let server = StubServer { request in
            request.path.hasPrefix("/app/v1/artifacts/") ? .json(200, Self.artifacts) : .json(200, Self.docs)
        }
        let store = ArtifactsLibraryStore(client: server.client)
        await store.refresh(instances: ["first", "second"])
        let first = try rows("first")
        let second = try rows("second")
        server.setAnswer { request in
            switch request.path {
            case "/app/v1/artifacts/first": return .json(500, Self.artifactFailure)
            case "/app/v1/docs/first": return .json(200, Self.docs.replacingOccurrences(of: "Résumé", with: "Summary"))
            case "/app/v1/artifacts/second": return .json(200, Self.emptyArtifacts)
            default: return .json(200, Self.docs)
            }
        }
        await store.refresh(instances: ["first", "second"])
        #expect(store.failures == ["first": "artifacts: Artifacts unavailable."])
        #expect(store.items.filter { $0.instance == "first" && $0.isArtifact } == ArtifactsLibrary.merged([first.filter(\.isArtifact)]))
        #expect(store.items.filter { $0.instance == "first" && !$0.isArtifact }.map(\.title) == ["Summary", "notes.md"])
        #expect(store.items.filter { $0.instance == "second" } == ArtifactsLibrary.merged([second.filter { !$0.isArtifact }]))
        let previous = store.items
        server.setAnswer { request in
            switch request.path {
            case "/app/v1/artifacts/first": return .json(500, Self.artifactFailure)
            case "/app/v1/docs/first": return .json(500, Self.docFailure)
            case "/app/v1/artifacts/second": return .json(200, Self.emptyArtifacts)
            default: return .json(200, Self.docs)
            }
        }
        await store.refresh(instances: ["first", "second"])
        #expect(store.items == previous)
        #expect(store.failures == ["first": "artifacts: Artifacts unavailable.; documents: Documents unavailable."])
        server.setAnswer { request in
            request.path.hasPrefix("/app/v1/artifacts/") ? .json(200, Self.emptyArtifacts) : .json(200, Self.emptyDocs)
        }
        await store.refresh(instances: ["first", "second"])
        #expect(store.loaded && store.items.isEmpty && store.failures.isEmpty)
    }

    @Test func refreshDropsAnInstanceAndItsFailure() async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/second": return .json(500, Self.docFailure)
            case "/app/v1/docs/first": return .json(200, Self.docs)
            default: return .json(200, Self.artifacts)
            }
        }
        let store = ArtifactsLibraryStore(client: server.client)
        await store.refresh(instances: ["first", "second"])
        #expect(store.items.contains { $0.instance == "second" })
        #expect(store.failures == ["second": "documents: Documents unavailable."])
        #expect(store.state(instances: ["second"], filter: .artifacts).confirmed)
        #expect(!store.state(instances: ["second"], filter: .all).confirmed)
        await store.refresh(instances: ["first"])
        #expect(store.items == (try ArtifactsLibrary.merged([rows("first")])))
        #expect(store.failures.isEmpty)
        #expect(store.state(instances: ["second"], filter: .all) == ReadState())
        #expect(server.requests.count == 6)
        await store.refresh(instances: [])
        #expect(store.loaded && store.items.isEmpty && store.failures.isEmpty)
        #expect(server.requests.count == 6)
    }

    @Test func cancellingARefreshKeepsThePreviousState() async {
        let server = StubServer { request in
            request.path.hasPrefix("/app/v1/artifacts/") ? .json(500, Self.artifactFailure) : .json(200, Self.docs)
        }
        let store = ArtifactsLibraryStore(client: server.client)
        await store.refresh(instances: ["first"])
        let previous = store.items
        let failures = store.failures
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var held = StubServer.Response.json(200, Self.emptyDocs)
        held.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let reply = held
        server.setAnswer { request in
            if request.path.hasPrefix("/app/v1/artifacts/") { throw URLError(.cancelled) }
            return reply
        }
        let task = Task { await store.refresh(instances: ["first"]) }
        for await _ in began.stream { break }
        task.cancel()
        await task.value
        #expect(store.loaded && store.items == previous && store.failures == failures)
        #expect(!store.state(instances: ["first"], filter: .artifacts).answered)
        #expect(store.state(instances: ["first"], filter: .documents).confirmed)
    }
}

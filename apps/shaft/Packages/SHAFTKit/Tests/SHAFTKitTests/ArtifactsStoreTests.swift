import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct ArtifactsStoreTests {
    nonisolated private static let list = #"{"dir":"notes/artifacts","artifacts":[{"slug":"board","title":"Board","mtime":"2026-11-28T18:00:00+01:00","bytes":10,"version":"v1","problems":[]}]}"#
    nonisolated private static let page = #"{"slug":"board","title":"Board","version":"v1","problems":[],"html":"<p>x</p>"}"#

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
}

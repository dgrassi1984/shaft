import Foundation
import Observation
import Synchronization
import Testing
@testable import SHAFTKit

@Suite
@MainActor
struct PageMarksTests {
    @Test func modelsDecodeWithAndWithoutChangedAndDocumentVersion() throws {
        let decoder = SHAFTJSON.decoder()
        let encoder = SHAFTJSON.encoder()

        // ArtifactEntry with and without `changed`
        let artifactWith = try decoder.decode(ArtifactEntry.self, from: Data(
            #"{"slug":"board","title":"Board","mtime":"2026-11-03T14:00:00+01:00","bytes":100,"version":"v1","problems":[],"changed":true}"#.utf8))
        #expect(artifactWith.changed == true)
        let artifactWithout = try decoder.decode(ArtifactEntry.self, from: Data(
            #"{"slug":"board","title":"Board","mtime":"2026-11-03T14:00:00+01:00","bytes":100,"version":"v1","problems":[]}"#.utf8))
        #expect(artifactWithout.changed == false)
        let encodedArtifactWith = try JSONSerialization.jsonObject(with: encoder.encode(artifactWith)) as? [String: Any]
        let encodedArtifactWithout = try JSONSerialization.jsonObject(with: encoder.encode(artifactWithout)) as? [String: Any]
        #expect(encodedArtifactWith?["changed"] as? Bool == true)
        #expect(encodedArtifactWithout?["changed"] == nil)

        // DocEntry with and without `changed`
        let docWith = try decoder.decode(DocEntry.self, from: Data(
            #"{"path":"plan.md","bytes":10,"mtime":"2026-11-03T14:00:00+01:00","sha":"abc","too_big":false,"open_comments":0,"in_chat":false,"changed":true}"#.utf8))
        #expect(docWith.changed == true)
        let docWithout = try decoder.decode(DocEntry.self, from: Data(
            #"{"path":"plan.md","bytes":10,"mtime":"2026-11-03T14:00:00+01:00","sha":"abc","too_big":false,"open_comments":0,"in_chat":false}"#.utf8))
        #expect(docWithout.changed == false)
        let encodedDocWith = try JSONSerialization.jsonObject(with: encoder.encode(docWith)) as? [String: Any]
        let encodedDocWithout = try JSONSerialization.jsonObject(with: encoder.encode(docWithout)) as? [String: Any]
        #expect(encodedDocWith?["changed"] as? Bool == true)
        #expect(encodedDocWithout?["changed"] == nil)
        #expect(try decoder.decode(DocEntry.self, from: encoder.encode(docWithout)) == docWithout)

        // SidebarPin: artifact with changed, document with version+changed, legacy without either
        let artPin = try decoder.decode(SidebarPin.self, from: Data(
            #"{"kind":"artifact","instance":"wisp","slug":"board","title":"Board","version":"v2","changed":true}"#.utf8))
        #expect(artPin.kind == .artifact && artPin.version == "v2" && artPin.changed == true)

        let docPin = try decoder.decode(SidebarPin.self, from: Data(
            #"{"kind":"document","instance":"wisp","path":"q4/plan.md","title":"Plan","version":"sha-1","changed":true}"#.utf8))
        #expect(docPin.kind == .document && docPin.path == "q4/plan.md" && docPin.version == "sha-1" && docPin.changed == true)

        let oldDocPin = try decoder.decode(SidebarPin.self, from: Data(
            #"{"kind":"document","instance":"wisp","path":"q4/plan.md","title":"Plan"}"#.utf8))
        #expect(oldDocPin.kind == .document && oldDocPin.version == "" && oldDocPin.changed == false)

        let legacyPin = try decoder.decode(SidebarPin.self, from: Data(
            #"{"instance":"wisp","slug":"board","title":"Board","version":"v2"}"#.utf8))
        #expect(legacyPin.kind == .artifact && legacyPin.changed == false)

        let encodedDocPin = try JSONSerialization.jsonObject(with: encoder.encode(docPin)) as? [String: Any]
        let encodedLegacyPin = try JSONSerialization.jsonObject(with: encoder.encode(legacyPin)) as? [String: Any]
        #expect(encodedDocPin?["version"] as? String == "sha-1")
        #expect(encodedDocPin?["changed"] as? Bool == true)
        #expect(encodedLegacyPin?["changed"] == nil)
    }

    /// A pin equal to its old self although `changed` moved was assigned without telling the views: no dot came.
    @Test func aPinThatOnlyChangedKeepsItsIdAndRedrawsTheSidebar() async throws {
        let folder = try temporaryFolder("page-marks-pins")
        defer { try? FileManager.default.removeItem(at: folder) }
        let changed = Atomic(false)
        let server = StubServer { _ in
            .json(200, #"{"instances": [], "badge": 0, "pins": [], "sidebar_pins": [{"kind":"document","instance":"wisp","path":"plan.md","title":"Plan","version":"v1","changed":\#(changed.load(ordering: .relaxed))}]}"#)
        }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder))
        await store.refresh()
        let before = try #require(store.pins.first)
        let notified = Atomic(false)
        withObservationTracking { _ = store.pins } onChange: { notified.store(true, ordering: .relaxed) }
        changed.store(true, ordering: .relaxed)
        await store.refresh()
        let after = try #require(store.pins.first)
        #expect(after.id == before.id)
        #expect(after.changed && after != before)
        let redrawn = notified.load(ordering: .relaxed)
        #expect(redrawn)
    }

    @Test func hidesLocallyAtOnceDeduplicatesInFlightAndReportsEveryRead() async throws {
        let gate = AsyncStream<Void>.makeStream()
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp/seen":
                var response = StubServer.Response.json(200, #"{"seen": true}"#)
                response.beforeReply = { for await _ in gate.stream {} }
                return response
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "not found"}}"#)
            }
        }
        let marks = PageMarks(client: server.client)
        let id = PageMarks.id(instance: "wisp", page: .artifact(slug: "board"))
        #expect(marks.isNew(id: id, version: "v1", changed: true))

        // Local hide happens immediately, before the POST finishes.
        let task = try #require(marks.read(instance: "wisp", slug: "board", version: "v1"))
        #expect(!marks.isNew(id: id, version: "v1", changed: true))

        // A second read for the same in-flight version sends no duplicate POST.
        _ = marks.read(instance: "wisp", slug: "board", version: "v1")

        gate.continuation.finish()
        await task.value

        #expect(server.requests.count == 1)
        let first = try #require(server.requests.first)
        #expect(first.method == "POST")
        #expect(first.path == "/app/v1/artifacts/wisp/seen")
        #expect(first.json?["slug"] as? String == "board")
        #expect(first.json?["version"] as? String == "v1")

        // A stale list answer still reporting v1 with changed: true does not flash the dot back.
        #expect(!marks.isNew(id: id, version: "v1", changed: true))

        // The page may have been deleted and recreated with the same version.
        let reopened = try #require(marks.read(instance: "wisp", slug: "board", version: "v1"))
        await reopened.value
        #expect(server.requests.count == 2)
        #expect(server.requests.last?.json?["version"] as? String == "v1")

        // A newer version shows the dot again and reports once read.
        #expect(marks.isNew(id: id, version: "v2", changed: true))
        let secondTask = try #require(marks.read(instance: "wisp", slug: "board", version: "v2"))
        await secondTask.value
        #expect(server.requests.count == 3)
        #expect(server.requests.last?.json?["version"] as? String == "v2")
    }

    @Test func networkFailureRetriesAfterNextSuccessfulInstancesRefresh() async throws {
        let folder = try temporaryFolder("page-marks-retry")
        defer { try? FileManager.default.removeItem(at: folder) }
        let online = Atomic(false)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/wisp/seen":
                guard online.load(ordering: .relaxed) else { throw StubServer.NetworkDown() }
                return .json(200, #"{"seen": true}"#)
            case "/app/v1/instances":
                guard online.load(ordering: .relaxed) else { throw StubServer.NetworkDown() }
                return .json(200, #"{"instances": [], "badge": 0, "pins": [], "sidebar_pins": []}"#)
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "not found"}}"#)
            }
        }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder))
        let id = PageMarks.id(instance: "wisp", page: .document(path: "notes/plan.md"))

        let failed = try #require(store.pageMarks.read(instance: "wisp", path: "notes/plan.md", sha: "sha-1"))
        await failed.value
        // Hidden locally while pending retry, and nothing surfaced to the operator.
        #expect(!store.pageMarks.isNew(id: id, version: "sha-1", changed: true))
        #expect(store.error == nil)
        #expect(server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }.count == 1)

        // Network returns: next successful InstancesStore.refresh() retries and acknowledges it.
        online.store(true, ordering: .relaxed)
        await store.refresh()
        #expect(store.error == nil)
        let seenPosts = server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }
        #expect(seenPosts.count == 2)
        #expect(seenPosts.last?.json?["path"] as? String == "notes/plan.md")
        #expect(seenPosts.last?.json?["sha"] as? String == "sha-1")

        // A subsequent refresh does not retry an already acknowledged mark.
        await store.refresh()
        #expect(server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }.count == 2)
    }

    @Test func seenFalseAnd404AreDroppedAndNotRetried() async throws {
        let folder = try temporaryFolder("page-marks-drop")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/wisp/seen":
                let version = request.json?["version"] as? String
                return .json(200, version == "v2" ? #"{"seen": true}"# : #"{"seen": false}"#)
            case "/app/v1/docs/wisp/seen":
                return .json(404, #"{"error": {"code": "not_found", "message": "gone"}}"#)
            case "/app/v1/instances":
                return .json(200, #"{"instances": [], "badge": 0, "pins": [], "sidebar_pins": []}"#)
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "not found"}}"#)
            }
        }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder))
        let artID = PageMarks.id(instance: "wisp", page: .artifact(slug: "board"))
        let docID = PageMarks.id(instance: "wisp", page: .document(path: "old.md"))

        await store.pageMarks.read(instance: "wisp", slug: "board", version: "v1")?.value
        await store.pageMarks.read(instance: "wisp", path: "old.md", sha: "sha-old")?.value
        #expect(store.error == nil)
        #expect(store.pageMarks.isNew(id: artID, version: "v1", changed: true))
        #expect(store.pageMarks.isNew(id: docID, version: "sha-old", changed: true))

        // Neither seen: false nor 404 is retried on refresh.
        await store.refresh()
        #expect(server.requests.filter { $0.path == "/app/v1/artifacts/wisp/seen" }.count == 1)
        #expect(server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }.count == 1)

        // Following to the newer version reports and acknowledges it.
        await store.pageMarks.read(instance: "wisp", slug: "board", version: "v2")?.value
        #expect(server.requests.filter { $0.path == "/app/v1/artifacts/wisp/seen" }.count == 2)
        #expect(!store.pageMarks.isNew(id: artID, version: "v2", changed: true))
    }

    @Test(arguments: [400, 401, 403, 408, 409, 429, 503])
    func httpFailuresRetryAfterRefreshOnlyWhenTransient(status: Int) async throws {
        let folder = try temporaryFolder("page-marks-http")
        defer { try? FileManager.default.removeItem(at: folder) }
        let failed = Atomic(true)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/wisp/seen":
                if failed.load(ordering: .relaxed) {
                    return .json(status, #"{"error":{"code":"failure","message":"failed"}}"#)
                }
                return .json(200, #"{"seen":true}"#)
            case "/app/v1/instances":
                return .json(200, #"{"instances":[],"badge":0,"pins":[],"sidebar_pins":[]}"#)
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"not found"}}"#)
            }
        }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder))
        let id = PageMarks.id(instance: "wisp", page: .document(path: "plan.md"))
        let retry = [401, 408, 429, 503].contains(status)
        await store.pageMarks.read(instance: "wisp", path: "plan.md", sha: "v1")?.value
        #expect(store.pageMarks.isNew(id: id, version: "v1", changed: true) == !retry)
        #expect(server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }.count == 1)
        failed.store(false, ordering: .relaxed)
        await store.refresh()
        #expect(server.requests.filter { $0.path == "/app/v1/docs/wisp/seen" }.count == (retry ? 2 : 1))
        #expect(store.pageMarks.isNew(id: id, version: "v1", changed: true) == !retry)
    }

    @Test func tooBigDocumentMarkClearsAndDocumentsStoreTracksTooBigPath() async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/wisp/doc":
                return .json(409, #"{"error": {"code": "too_big", "message": "Over 256 KB."}}"#)
            case "/app/v1/docs/wisp/seen":
                return .json(200, #"{"seen": true}"#)
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "not found"}}"#)
            }
        }
        let docs = DocumentsStore(client: server.client, instance: "wisp")
        await docs.load("huge.md")
        #expect(docs.tooBigPath == "huge.md")

        let marks = PageMarks(client: server.client)
        let id = PageMarks.id(instance: "wisp", page: .document(path: "huge.md"))
        await marks.read(instance: "wisp", path: "huge.md", sha: "too-big")?.value
        #expect(!marks.isNew(id: id, version: "too-big", changed: true))
        let post = try #require(server.requests.last { $0.path == "/app/v1/docs/wisp/seen" })
        #expect(post.json?["path"] as? String == "huge.md")
        #expect(post.json?["sha"] as? String == "too-big")

        docs.close()
        #expect(docs.tooBigPath == nil)
    }

    @Test func listConfirmedStaysFalseOnCachedLoadUntilServerAnswers() async throws {
        let folder = try temporaryFolder("page-marks-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances":
                return .json(200, #"{"instances": [], "badge": 0, "pins": [], "sidebar_pins": [{"kind":"document","instance":"wisp","path":"plan.md","title":"Plan","version":"v1","changed":true}]}"#)
            case "/app/v1/docs/wisp":
                return .json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[{"path":"sub/plan.md","bytes":10,"mtime":"2026-11-03T14:00:00+01:00","sha":"v1","too_big":false,"open_comments":0,"in_chat":false,"changed":true}]}"#)
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "not found"}}"#)
            }
        }
        let client = APIClient(credential: server.client.credential, session: server.client.session, cache: cache)
        let seedStore = InstancesStore(client: client, outbox: try Outbox(directory: folder.appending(path: "o1")),
                                       drafts: DraftStore(directory: folder.appending(path: "d1")))
        await seedStore.refresh()
        #expect(seedStore.listConfirmed)

        let seedDocs = DocumentsStore(client: client, instance: "wisp")
        await seedDocs.refresh()
        #expect(seedDocs.listConfirmed)
        #expect(DocsTree.level(seedDocs.list?.docs ?? [], in: "").folders.first?.changed == true)

        // Fresh stores restore from disk cache first: listConfirmed stays false until server answers.
        let coldStore = InstancesStore(client: client, outbox: try Outbox(directory: folder.appending(path: "o2")),
                                       drafts: DraftStore(directory: folder.appending(path: "d2")))
        await coldStore.restoreResponses()
        #expect(coldStore.pins.count == 1)
        #expect(!coldStore.listConfirmed)
        await coldStore.refresh()
        #expect(coldStore.listConfirmed)
    }

    @Test func demoServerServesChangedAndRecordsSeenMarksInMemory() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: ServerCredential(baseURL: DemoServer.baseURL, device: "demo",
                                                            secret: "demo", name: "demo", login: "demo"),
                               session: run.session)

        // Artifact starts changed; wrong version returns seen: false; right version clears it.
        let beforeArt = try #require(try await client.artifacts("tundra").artifacts.first)
        #expect(beforeArt.changed)
        let staleArt = try await client.markArtifactSeen("tundra", slug: beforeArt.slug, version: "wrong")
        #expect(!staleArt.seen)
        #expect(try await client.artifacts("tundra").artifacts.first?.changed == true)

        let okArt = try await client.markArtifactSeen("tundra", slug: beforeArt.slug, version: beforeArt.version)
        #expect(okArt.seen)
        #expect(try await client.artifacts("tundra").artifacts.first?.changed == false)

        // Document starts changed and carries version+changed when pinned; marking seen clears both.
        let beforeDoc = try #require(try await client.docs("ada").docs.first)
        #expect(beforeDoc.changed)
        let pinned = try await client.setDocPin("ada", path: beforeDoc.path, pinned: true).shown
        let docPin = try #require(pinned.first { $0.path == beforeDoc.path })
        #expect(docPin.version == beforeDoc.sha && docPin.changed)

        let staleDoc = try await client.markDocSeen("ada", path: beforeDoc.path, sha: "wrong")
        #expect(!staleDoc.seen)
        let okDoc = try await client.markDocSeen("ada", path: beforeDoc.path, sha: beforeDoc.sha)
        #expect(okDoc.seen)
        #expect(try await client.docs("ada").docs.first?.changed == false)

        if case .value(let listed, _) = try await client.instances() {
            let refreshedPin = try #require(listed.sidebarPins?.first { $0.path == beforeDoc.path })
            #expect(!refreshedPin.changed && refreshedPin.version == beforeDoc.sha)
        } else {
            Issue.record("Expected instances response")
        }
    }
}

import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct ScreenCacheTests {
    private typealias Screen = (refresh: @MainActor () async -> Void, value: @MainActor () -> String?)

    /// The first network answer is held until the restored value is observed. Replacing the disk entry afterwards
    /// must never replace a value the screen already received from the server.
    private func check(_ path: String, query: [URLQueryItem] = [], cached: String, live: String,
                       etag: Bool = false, before: String?, after: String?,
                       other: @escaping @Sendable (StubServer.Request) -> StubServer.Response = { _ in .json(404, "{}") },
                       screen: (APIClient, URL) throws -> Screen) async throws {
        let folder = try temporaryFolder("screen-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let key = APIClient.cacheKey(path, query: query)
        await cache.store(Data(cached.utf8), etag: "old", for: key)
        let gate = ScreenCacheGate()
        let server = StubServer { request in
            guard request.path == path else { return other(request) }
            var response = StubServer.Response.json(200, live, headers: ["ETag": "new"])
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let view = try screen(client, folder)
        let first = Task { await view.refresh() }
        defer { first.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(view.value() == before)
        if etag {
            #expect(server.requests.first { $0.path == path }?.header("If-None-Match") == "old")
        }
        await gate.release()
        await first.value
        #expect(view.value() == after)
        #expect(await cache.load(key)?.etag == "new")
        await cache.store(Data(cached.utf8), etag: "old", for: key)

        let later = ScreenCacheGate()
        server.setAnswer { request in
            guard request.path == path else { return other(request) }
            var response = StubServer.Response.json(200, live)
            response.beforeReply = { await later.hold() }
            return response
        }
        let second = Task { await view.refresh() }
        defer { second.cancel(); Task { await later.release() } }
        try #require(await eventually { await later.entered })
        #expect(view.value() == after)
        if etag {
            #expect(server.requests.last { $0.path == path }?.header("If-None-Match") == "new")
        }
        await later.release()
        await second.value
    }

    @Test func cachedEmptyInstancesNeedALiveAnswer() async throws {
        let folder = try temporaryFolder("empty-instances-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let path = "/app/v1/instances"
        await cache.store(Data(#"{"instances":[],"badge":0}"#.utf8), etag: "old", for: path)
        let server = StubServer { _ in throw URLError(.cancelled) }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = InstancesStore(client: client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))

        await store.restoreResponses()
        #expect(store.loaded)
        #expect(store.listRead.isPending(hasRows: !store.instances.isEmpty))
        await store.refresh()
        #expect(store.listRead == ReadState())
        #expect(store.error == nil)

        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(store.listRead.isEmpty(hasRows: !store.instances.isEmpty))
        #expect(server.requests.last { $0.path == path }?.header("If-None-Match") == "old")

        server.setAnswer { _ in .json(503, #"{"error":{"code":"down","message":"Offline"}}"#) }
        await store.refresh()
        #expect(store.listRead.failure == "Offline")
        #expect(!store.listRead.isEmpty(hasRows: !store.instances.isEmpty))
    }

    @Test func threadsAndNotesKeepReadStatePerInstance() async throws {
        let folder = try temporaryFolder("threads-and-notes-reads")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let instances = try DecodingTests.fixture("instances")
        let threads = #"{"threads":[],"from":{"line":"","unread":false}}"#
        await cache.store(instances, etag: "old", for: "/app/v1/instances")
        await cache.store(Data(threads.utf8), etag: nil, for: "/app/v1/threads/wisp")
        let server = StubServer { _ in throw URLError(.cancelled) }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = InstancesStore(client: client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))

        await store.restoreResponses()
        #expect(store.threads("wisp")?.threads == [])
        await store.refreshThreads("wisp")
        await store.refreshNotes("wisp")
        #expect(store.threadsRead["wisp"] == nil)
        #expect(store.notesRead["wisp"] == nil)

        server.setAnswer { request in
            request.path.hasPrefix("/app/v1/threads/") ? .json(200, threads) : .json(200, #"{"notes":[]}"#)
        }
        await store.refreshThreads("wisp")
        await store.refreshNotes("wisp")
        #expect(store.threadsRead["wisp"]?.isEmpty(hasRows: store.threads("wisp")?.threads.isEmpty == false) == true)
        #expect(store.notesRead["wisp"]?.isEmpty(hasRows: store.pendingNotes["wisp"]?.isEmpty == false) == true)

        server.setAnswer { _ in .json(503, #"{"error":{"code":"down","message":"Offline"}}"#) }
        await store.refreshThreads("wisp")
        await store.refreshNotes("wisp")
        #expect(store.threadsRead["wisp"]?.failure == "Offline")
        #expect(store.notesRead["wisp"]?.failure == "Offline")
        #expect(store.threadsRead["wisp"]?.isEmpty(hasRows: false) == false)
        #expect(store.notesRead["wisp"]?.isEmpty(hasRows: false) == false)
    }

    @Test func waiting() async throws {
        let cached = #"{"items":[{"kind":"question","id":"one","instance":"example","title":"Old"}],"count":1,"by_instance":{"example":1}}"#
        let live = #"{"items":[],"count":0,"by_instance":{}}"#
        try await check("/app/v1/waiting", cached: cached, live: live, etag: true, before: "Old", after: nil) { client, _ in
            let store = WaitingStore(client: client)
            return ({ await store.refresh() }, { store.items.first?.title })
        }
    }

    @Test func notModifiedConfirmsTheRestoredList() async throws {
        let folder = try temporaryFolder("screen-304")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/waiting"
        let cached = #"{"items":[{"kind":"question","id":"one","title":"Old"}],"count":1,"by_instance":{}}"#
        await cache.store(Data(cached.utf8), etag: "old", for: path)
        let server = StubServer { _ in .notModified }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = WaitingStore(client: client)
        await store.refresh()
        #expect(store.items.first?.title == "Old")
        #expect(store.loaded && store.error == nil)
        #expect(server.requests.first?.header("If-None-Match") == "old")
        server.setAnswer { _ in .json(401, "{}") }
        await store.refresh()
        #expect(await cache.load(path) == nil)
    }

    @Test func approvals() async throws {
        let cached = #"""
        {"approvals":[{"id":"one","instance":"example","state":"pending","action":"move","headline":"Old","title":"Old",
        "when":"Tomorrow","changes":[],"calendar":"Primary","notified":[],"warnings":[],"can_overreach":false,
        "created_at":"2026-12-10T16:00:00Z","expires_at":"2026-12-11T16:00:00Z","result":""}],"pending":1}
        """#
        try await check("/app/v1/approvals", cached: cached, live: #"{"approvals":[],"pending":0}"#,
                        etag: true, before: "Old", after: nil) { client, _ in
            let store = ApprovalsStore(client: client)
            return ({ await store.refresh() }, { store.approvals.first?.title })
        }
    }

    @Test func reminders() async throws {
        let cached = #"{"reminders":[\#(RemindersTests.row)],"due":1,"open":1,"enabled":[]}"#
        let live = #"{"reminders":[],"due":0,"open":0,"enabled":[]}"#
        try await check("/app/v1/reminders", cached: cached, live: live, etag: true,
                        before: "Renew the passport", after: nil) { client, _ in
            let store = RemindersStore(client: client)
            return ({ await store.refresh() }, { store.reminders.first?.title })
        }
    }

    @Test func meetings() async throws {
        let cached = #"""
        {"meetings":[{"id":"one","title":"Old","created":"2026-12-10T16:00:00Z","started":"2026-12-10T16:00:00Z",
        "mode":"online","device":"example","state":"ready","ext":"m4a","chunk_size":8388608,"chunks_received":[]}]}
        """#
        try await check("/app/v1/meetings", cached: cached, live: #"{"meetings":[]}"#, before: "Old", after: nil) { client, _ in
            let store = MeetingsStore(client: client)
            return ({ await store.refresh() }, { store.meetings.first?.title })
        }
    }

    @Test(arguments: [
        ("reminders", #"{"reminders":[],"due":0,"open":0,"enabled":[]}"#),
        ("meetings", #"{"meetings":[]}"#),
        ("unread", #"{"conversations":[]}"#),
        ("approvals", #"{"approvals":[],"pending":0}"#),
    ])
    func cachedEmptyNeedsALiveAnswer(resource: String, empty: String) async throws {
        let folder = try temporaryFolder("screen-empty-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/\(resource)"
        await cache.store(Data(empty.utf8), etag: "old", for: path)
        let gate = ScreenCacheGate()
        let server = StubServer { _ in
            var response = StubServer.Response.json(200, empty)
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let screen: (refresh: @MainActor () async -> Void, loaded: @MainActor () -> Bool,
                     read: @MainActor () -> ReadState, hasRows: @MainActor () -> Bool)
        switch resource {
        case "reminders":
            let store = RemindersStore(client: client)
            screen = ({ await store.refresh() }, { store.loaded }, { store.listRead }, { !store.reminders.isEmpty })
        case "meetings":
            let store = MeetingsStore(client: client)
            screen = ({ await store.refresh() }, { store.listLoaded }, { store.listRead }, { !store.meetings.isEmpty })
        case "unread":
            let store = UnreadStore(client: client)
            screen = ({ await store.refresh() }, { store.loaded }, { store.listRead }, { !store.conversations.isEmpty })
        case "approvals":
            let store = ApprovalsStore(client: client)
            screen = ({ await store.refresh() }, { store.loaded }, { store.listRead }, { !store.approvals.isEmpty })
        default:
            Issue.record("Unexpected resource \(resource)")
            return
        }

        let first = Task { await screen.refresh() }
        defer { first.cancel(); Task { await gate.release() } }
        try #require(await eventually(within: .seconds(5)) { await gate.entered })
        #expect(screen.loaded())
        #expect(screen.read().isPending(hasRows: screen.hasRows()))
        first.cancel()
        await gate.release()
        await first.value
        #expect(screen.read() == ReadState())

        server.setAnswer { _ in resource == "meetings" ? .json(200, empty) : .notModified }
        await screen.refresh()
        #expect(screen.read().isEmpty(hasRows: screen.hasRows()))
        if resource != "meetings" {
            #expect(server.requests.last?.header("If-None-Match") == "old")
        }

        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Read failed."}}"#) }
        await screen.refresh()
        #expect(screen.read().failure == "Read failed.")
        #expect(!screen.read().isEmpty(hasRows: screen.hasRows()))
    }

    @Test func documents() async throws {
        let cached = String(decoding: try DecodingTests.fixture("docs"), as: UTF8.self)
        try await check("/app/v1/docs/example", query: [URLQueryItem(name: "cid", value: "web-a")],
                        cached: cached, live: #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#,
                        before: "ledger.md", after: nil) { client, _ in
            let store = DocumentsStore(client: client, instance: "example", cid: "web-a")
            return ({ await store.refresh() }, { store.list?.docs.first?.path })
        }
    }

    @Test func documentsAreEmptyOnlyOnceTheServerSaidSo() async throws {
        let folder = try temporaryFolder("document-list-read")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/docs/example"
        let empty = #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#
        let first = APIClient.cacheKey(path, query: [URLQueryItem(name: "cid", value: "first")])
        await cache.store(Data(empty.utf8), etag: nil, for: first)

        let gate = ScreenCacheGate()
        let server = StubServer { _ in
            var response = StubServer.Response.json(200, empty)
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = DocumentsStore(client: client, instance: "example", cid: "first")
        let initial = Task { await store.refresh() }
        defer { initial.cancel(); Task { await gate.release() } }
        try #require(await eventually(within: .seconds(3)) { await gate.entered })
        #expect(store.list?.docs.isEmpty == true)
        #expect(store.listRead.isPending(hasRows: false))
        initial.cancel()
        await gate.release()
        await initial.value
        #expect(store.listRead == ReadState())

        await store.refresh()
        #expect(store.listRead.isEmpty(hasRows: false))
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"List failed"}}"#) }
        await store.refresh()
        #expect(!store.listRead.isEmpty(hasRows: false))
        #expect(store.listRead.failure == "List failed")
        #expect(store.error == nil)
    }

    @Test func artifacts() async throws {
        let cached = String(decoding: try DecodingTests.fixture("artifacts"), as: UTF8.self)
        try await check("/app/v1/artifacts/example", cached: cached, live: #"{"dir":"notes/artifacts","artifacts":[]}"#,
                        before: "Ledger board", after: nil) { client, _ in
            let store = ArtifactsStore(client: client, instance: "example")
            return ({ await store.refresh() }, { store.list?.artifacts.first?.title })
        }
    }

    @Test func artifactPanelConfirmsEmptyOnlyOnSuccess() async throws {
        let path = "/app/v1/artifacts/example"
        let empty = #"{"dir":"notes/artifacts","artifacts":[]}"#
        let folder = try temporaryFolder("artifact-panel-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        await cache.store(Data(empty.utf8), etag: nil, for: path)
        let gate = ScreenCacheGate()
        let server = StubServer { _ in
            var response = StubServer.Response.json(200, empty)
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = ArtifactsStore(client: client, instance: "example")
        let first = Task { await store.refresh() }
        defer { first.cancel(); Task { await gate.release() } }
        try #require(await eventually(within: .seconds(3)) { await gate.entered })
        #expect(store.list?.artifacts.isEmpty == true)
        #expect(store.listRead.isPending(hasRows: false))
        await gate.release()
        await first.value
        #expect(store.listRead.isEmpty(hasRows: false))
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Unavailable."}}"#) }
        await store.follow()
        #expect(store.list?.artifacts.isEmpty == true)
        #expect(store.listRead.failure == "Unavailable.")
        #expect(!store.listRead.isEmpty(hasRows: false))
        #expect(store.error == nil)
        #expect(ArtifactsStore(client: client, instance: "other").listRead == ReadState())
    }

    @Test func artifactLibraryRestoresBothListsAndAppliesEachLiveAnswer() async throws {
        let names = ["example"]
        let artifactPath = "/app/v1/artifacts/example"
        let docPath = "/app/v1/docs/example"
        let folder = try temporaryFolder("artifact-library-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let cachedArtifacts = try DecodingTests.fixture("artifacts")
        let cachedDocs = try DecodingTests.fixture("docs")
        let liveArtifacts = String(decoding: cachedArtifacts, as: UTF8.self)
            .replacingOccurrences(of: "Ledger board", with: "Updated board")
        await cache.store(cachedArtifacts, etag: nil, for: artifactPath)
        await cache.store(cachedDocs, etag: nil, for: docPath)
        let artifactGate = ScreenCacheGate()
        let docGate = ScreenCacheGate()
        let server = StubServer { request in
            let artifacts = request.path == artifactPath
            var response = artifacts ? StubServer.Response.json(200, liveArtifacts)
                : .json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
            response.beforeReply = { await (artifacts ? artifactGate : docGate).hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = ArtifactsLibraryStore(client: client)
        let first = Task { await store.refresh(instances: names) }
        defer {
            first.cancel()
            Task { await artifactGate.release(); await docGate.release() }
        }
        try #require(await eventually(within: .seconds(2)) { await docGate.entered })
        #expect(store.items.contains { $0.isArtifact && $0.title == "Ledger board" })
        #expect(store.items.contains { !$0.isArtifact && $0.pin.id == "example/doc:ledger.md" })
        #expect(store.state(instances: names, filter: .all).isUpdating(hasRows: true))

        await artifactGate.release()
        try #require(await eventually(within: .seconds(2)) { store.state(instances: names, filter: .artifacts).confirmed })
        #expect(store.items.contains { $0.isArtifact && $0.title == "Updated board" })
        #expect(store.items.contains { !$0.isArtifact })
        #expect(store.state(instances: names, filter: .documents) == ReadState())
        #expect(!store.loaded)
        await docGate.release()
        await first.value
        #expect(store.state(instances: names, filter: .all).confirmed)
        #expect(store.items.allSatisfy { $0.isArtifact })

        store.retainInstances([])
        #expect(store.items.isEmpty)
        #expect(store.state(instances: names, filter: .all) == ReadState())
        let emptyGate = ScreenCacheGate()
        server.setAnswer { request in
            guard request.path == docPath else { return .json(200, liveArtifacts) }
            var response = StubServer.Response.json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
            response.beforeReply = { await emptyGate.hold() }
            return response
        }
        let second = Task { await store.refresh(instances: names) }
        defer { second.cancel(); Task { await emptyGate.release() } }
        try #require(await eventually(within: .seconds(2)) { await emptyGate.entered })
        #expect(store.items.allSatisfy { $0.isArtifact })
        #expect(store.state(instances: names, filter: .documents).isPending(hasRows: false))
        await emptyGate.release()
        await second.value
        #expect(store.state(instances: names, filter: .documents).isEmpty(hasRows: false))

        server.setAnswer { request in
            request.path == docPath
                ? .json(500, #"{"error":{"code":"internal","message":"Unavailable."}}"#) : .json(200, liveArtifacts)
        }
        await store.refresh(instances: names)
        #expect(store.state(instances: names, filter: .documents).failure == "Unavailable.")
        #expect(!store.state(instances: names, filter: .documents).isEmpty(hasRows: false))
        #expect(store.state(instances: names, filter: .artifacts).confirmed)
    }

    @Test func planAndCycles() async throws {
        let plan = String(decoding: try DecodingTests.fixture("plan"), as: UTF8.self)
        let days = String(decoding: try DecodingTests.fixture("cycles"), as: UTF8.self)
        try await check("/app/v1/plan/example", cached: plan,
                        live: plan.replacingOccurrences(of: "Review totals", with: "New plan"),
                        etag: true, before: "Review totals", after: "New plan",
                        other: { _ in .json(200, days) }) { client, _ in
            let store = CyclesStore(client: client, instance: "example")
            return ({ await store.refresh() }, { store.plan?.nextStep?.action })
        }
        try await check("/app/v1/cycles/example", query: [URLQueryItem(name: "filter", value: "")],
                        cached: days, live: #"{"days":[],"next":null,"judge_error":""}"#,
                        etag: true, before: "2026-11-03", after: nil,
                        other: { _ in .json(200, plan) }) { client, _ in
            let store = CyclesStore(client: client, instance: "example")
            return ({ await store.refresh() }, { store.days.first?.date })
        }
    }

    @Test func filteredCyclePageConfirmationFollowsTheFilter() async throws {
        let folder = try temporaryFolder("cycles-page-read")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/cycles/example"
        let empty = #"{"days":[],"next":null,"judge_error":""}"#
        let first = APIClient.cacheKey(path, query: [URLQueryItem(name: "filter", value: "")])
        let second = APIClient.cacheKey(path, query: [URLQueryItem(name: "filter", value: "yours")])
        await cache.store(Data(empty.utf8), etag: "page", for: first)
        await cache.store(try DecodingTests.fixture("cycles"), etag: "filtered", for: second)
        let plan = String(decoding: try DecodingTests.fixture("plan"), as: UTF8.self)
        let gate = ScreenCacheGate()
        let server = StubServer { request in
            guard request.path == path else { return .json(200, plan) }
            var response = StubServer.Response.notModified
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = CyclesStore(client: client, instance: "example")
        let initial = Task { await store.refresh() }
        defer { initial.cancel(); Task { await gate.release() } }
        try #require(await eventually(within: .seconds(3)) { await gate.entered })
        #expect(store.pageLoaded && store.days.isEmpty)
        #expect(store.pageRead.isPending(hasRows: false))
        initial.cancel()
        await gate.release()
        await initial.value
        #expect(store.pageRead == ReadState())

        await store.refresh()
        #expect(store.pageRead.isEmpty(hasRows: false))
        #expect(store.planRead.confirmed)

        let heldPlan = ScreenCacheGate()
        server.setAnswer { request in
            if request.path == path {
                return .json(500, #"{"error":{"code":"internal","message":"Page failed"}}"#)
            }
            var response = StubServer.Response.json(500, #"{"error":{"code":"internal","message":"Plan failed"}}"#)
            response.beforeReply = { await heldPlan.hold() }
            return response
        }
        let failing = Task { await store.refresh() }
        defer { failing.cancel(); Task { await heldPlan.release() } }
        try #require(await eventually(within: .seconds(3)) { store.pageRead.failure == "Page failed" })
        #expect(!store.pageRead.isEmpty(hasRows: false))
        #expect(store.planRead.confirmed)
        await heldPlan.release()
        await failing.value
        #expect(store.planRead.failure == "Plan failed")

        let filtered = ScreenCacheGate()
        server.setAnswer { request in
            guard request.path == path else { return .json(200, plan) }
            var response = StubServer.Response.notModified
            response.beforeReply = { await filtered.hold() }
            return response
        }
        let switched = Task { await store.setFilter("yours") }
        defer { switched.cancel(); Task { await filtered.release() } }
        try #require(await eventually(within: .seconds(3)) { await filtered.entered })
        #expect(store.days.first?.date == "2026-11-03")
        #expect(store.pageRead.isUpdating(hasRows: true))
        await filtered.release()
        await switched.value
        #expect(store.pageRead.confirmed)
    }

    @Test func cycleDetail() async throws {
        let ts = "2026-11-03T13:58:40"
        let cached = String(decoding: try DecodingTests.fixture("cycle"), as: UTF8.self)
        try await check("/app/v1/cycles/example/\(ts)", cached: cached,
                        live: cached.replacingOccurrences(of: "Ship report", with: "Live"),
                        before: "Ship report", after: "Live") { client, _ in
            let store = CyclesStore(client: client, instance: "example")
            return ({ await store.load(ts) }, { store.open?.planned?.goal })
        }
    }

    @Test func workDetailCacheWaitsForAnAnswerForTheSelectedKey() async throws {
        let folder = try temporaryFolder("work-detail-read")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let first = WorkKey(instance: "example", id: "first")
        let second = WorkKey(instance: "example", id: "second")
        let path = "/app/v1/work/example/first"
        let cached = #"{"id":"first","title":"Cached"}"#
        await cache.store(Data(cached.utf8), etag: "old", for: path)
        let gate = ScreenCacheGate()
        let server = StubServer { _ in
            var response = StubServer.Response.notModified
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = WorkStore(client: client)
        let initial = Task { await store.loadDetail(first) }
        defer { initial.cancel(); Task { await gate.release() } }
        try #require(await eventually(within: .seconds(3)) { await gate.entered })
        #expect(store.detail?.row.title == "Cached")
        #expect(store.detailRead.isUpdating(hasRows: true))
        initial.cancel()
        await gate.release()
        await initial.value
        #expect(store.detailKey == first)
        #expect(store.detailRead == ReadState())
        #expect(!store.detailLoading)

        await store.loadDetail(first)
        #expect(store.detailRead.confirmed)
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Detail failed"}}"#) }
        await store.loadDetail(first)
        #expect(store.detail?.row.title == "Cached")
        #expect(store.detailRead.failure == "Detail failed")

        let switched = ScreenCacheGate()
        server.setAnswer { _ in
            var response = StubServer.Response.json(200, #"{"id":"second","title":"Live"}"#)
            response.beforeReply = { await switched.hold() }
            return response
        }
        let incoming = Task { await store.loadDetail(second) }
        defer { incoming.cancel(); Task { await switched.release() } }
        try #require(await eventually(within: .seconds(3)) { await switched.entered })
        #expect(store.detailKey == second)
        #expect(store.detail == nil)
        #expect(store.detailRead.isPending(hasRows: false))
        await switched.release()
        await incoming.value
        #expect(store.detailRead.confirmed)
        #expect(store.detail?.row.title == "Live")
    }

    @Test func usage() async throws {
        let cached = #"""
        {"instance":"example","model":"Old","periods":[],"cap":{"daily_usd":8},"unreadable_rows":0,"generated_at":"2026-12-10T16:00:00Z"}
        """#
        try await check("/app/v1/usage/example", cached: cached,
                        live: cached.replacingOccurrences(of: "Old", with: "Live"), before: "Old pending",
                        after: "Live confirmed") { client, folder in
            let owner = InstancesStore(client: client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                       drafts: DraftStore(directory: folder.appending(path: "drafts")))
            let store = owner.settings("example")
            return ({ await store.loadUsage() }, {
                store.usage.map { usage in
                    let empty = store.usageRead.isEmpty(hasRows: !usage.shownAllowances.isEmpty)
                    return "\(usage.model) \(empty ? "confirmed" : "pending")"
                }
            })
        }
    }

    @Test func calendarQueryAndChangelog() async throws {
        let folder = try temporaryFolder("screen-query-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let calendar = #"{"from":"2026-12-10","to":"2026-12-16","accounts":1,"events":[],"proposals":[],"problems":[]}"#
        let changelog = String(decoding: try DecodingTests.fixture("changelog"), as: UTF8.self)
        let server = StubServer { request in
            .json(200, request.path == "/app/v1/changelog" ? changelog : calendar)
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        _ = try await client.calendar(instance: "example", from: "2026-12-10", to: "2026-12-16")
        let path = "/app/v1/calendar/example"
        let query = [URLQueryItem(name: "from", value: "2026-12-10"), URLQueryItem(name: "to", value: "2026-12-16")]
        let other = [URLQueryItem(name: "from", value: "2026-12-17"), URLQueryItem(name: "to", value: "2026-12-23")]
        #expect(await client.cachedValue(path, query: query, as: CalendarListing.self)?.value.accounts == 1)
        #expect(await client.cachedValue(path, query: other, as: CalendarListing.self) == nil)
        let live = try await client.changelog()
        #expect(await client.cachedValue("/app/v1/changelog", as: ChangelogResponse.self)?.value == live)
        server.setAnswer { _ in .json(404, "{}") }
        _ = try? await client.calendar(instance: "example", from: "2026-12-10", to: "2026-12-16")
        _ = try? await client.changelog()
        #expect(await client.cachedValue(path, query: query, as: CalendarListing.self) == nil)
        #expect(await client.cachedValue("/app/v1/changelog", as: ChangelogResponse.self) == nil)
    }

    @Test func documentTextStillRequiresTheServer() async throws {
        let folder = try temporaryFolder("document-live-only")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/docs/example/doc"
        let query = [URLQueryItem(name: "path", value: "ledger.md")]
        let detail = try DecodingTests.fixture("doc-comments")
        await cache.store(detail, etag: nil, for: APIClient.cacheKey(path, query: query))
        let gate = ScreenCacheGate()
        let server = StubServer { _ in
            var response = StubServer.Response.data(detail)
            response.beforeReply = { await gate.hold() }
            return response
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = DocumentsStore(client: client, instance: "example")
        let loading = Task { await store.load("ledger.md") }
        defer { loading.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(store.open == nil)
        #expect(!(await store.comment(anchor: nil, text: "Draft", send: .now)))
        #expect(server.requests.count == 1)
        await gate.release()
        await loading.value
        #expect(store.open != nil)
    }

    @Test func lateCacheIsDiscarded() async throws {
        let folder = try temporaryFolder("late-screen-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let server = StubServer { _ in .notModified }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        await cache.store(Data(#"{"approvals":[],"pending":0}"#.utf8), etag: "old", for: "/app/v1/approvals")
        var checks = 0
        await client.restoreCached("/app/v1/approvals", as: ApprovalsResponse.self, if: {
            checks += 1
            return checks == 1
        }) { _, _ in Issue.record("A late cache replaced a live answer.") }
        #expect(checks == 2)
    }
}

private actor ScreenCacheGate {
    private(set) var entered = false
    private var released = false
    private var continuation: CheckedContinuation<Void, Never>?

    func hold() async {
        entered = true
        if released { return }
        await withCheckedContinuation { continuation = $0 }
    }

    func release() {
        released = true
        continuation?.resume()
        continuation = nil
    }
}

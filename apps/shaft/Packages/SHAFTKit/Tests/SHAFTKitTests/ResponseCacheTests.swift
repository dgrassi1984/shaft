import Foundation
import Testing
@testable import SHAFTKit

struct ResponseCacheTests {
    @Test func storeLoadReplaceRemoveAndCorrupt() async throws {
        let folder = try temporaryFolder("responses")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let bytes = Data("first".utf8)
        await cache.store(bytes, etag: "one", for: "/chat/example")
        let loaded = await cache.load("/chat/example")
        #expect(loaded?.data == bytes)
        #expect(loaded?.etag == "one")
        let second = Data("second".utf8)
        await cache.store(second, etag: nil, for: "/chat/example")
        #expect(await cache.load("/chat/example")?.data == second)
        #expect(await cache.load("/chat/example")?.etag == nil)
        let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        let file = try #require(files.first)
        #expect(files.count == 1 && file.lastPathComponent.count == 64)
        try Data("corrupt".utf8).write(to: file)
        #expect(await cache.load("/chat/example") == nil)
        #expect(!FileManager.default.fileExists(atPath: file.path))
        await cache.store(bytes, etag: nil, for: "a")
        await cache.store(bytes, etag: nil, for: "b")
        await cache.remove("a")
        #expect(await cache.load("a") == nil)
        #expect(await cache.load("b") != nil)
        await cache.removeAll()
        #expect(await cache.load("b") == nil)
    }

    @Test func pruneOldEntriesAndLimitSize() async throws {
        let folder = try temporaryFolder("response-prune")
        defer { try? FileManager.default.removeItem(at: folder) }
        let old = folder.appending(path: "old")
        let older = folder.appending(path: "older")
        let newest = folder.appending(path: "newest")
        try Data([0]).write(to: old)
        let large = Data(repeating: 1, count: 21_000_000)
        try large.write(to: older)
        try large.write(to: newest)
        let now = Date()
        try FileManager.default.setAttributes([.modificationDate: now.addingTimeInterval(-31 * 86400)],
                                               ofItemAtPath: old.path)
        try FileManager.default.setAttributes([.modificationDate: now.addingTimeInterval(-60)],
                                               ofItemAtPath: older.path)
        let cache = ResponseCache(directory: folder)
        _ = await cache.load("missing") // Queued behind the initial prune.
        #expect(!FileManager.default.fileExists(atPath: old.path))
        #expect(!FileManager.default.fileExists(atPath: older.path))
        #expect(FileManager.default.fileExists(atPath: newest.path))
    }

    @Test func decodesCachedResponseAndRemovesInvalidBody() async throws {
        let folder = try temporaryFolder("response-decode")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let server = StubServer { _ in .json(200, #"{"instances":[],"badge":0}"#, headers: ["ETag": "list"]) }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        _ = try await client.instances()
        let cached = await client.cachedValue("/app/v1/instances", as: InstancesResponse.self)
        #expect(cached?.etag == "list")
        #expect(cached?.value.instances.isEmpty == true)
        await cache.store(Data("invalid JSON".utf8), etag: nil, for: "/app/v1/instances")
        #expect(await client.cachedValue("/app/v1/instances", as: InstancesResponse.self) == nil)
        #expect(await cache.load("/app/v1/instances") == nil)
        let a = URLQueryItem(name: "a", value: "1")
        let b = URLQueryItem(name: "b", value: "2")
        #expect(APIClient.cacheKey("/path", query: [b, a]) == APIClient.cacheKey("/path", query: [a, b]))
    }
}

@MainActor
struct ResponseCacheStoresTests {
    private func makeStore(_ server: StubServer, folder: URL, cache: ResponseCache) throws -> InstancesStore {
        InstancesStore(client: APIClient(credential: server.credential, session: server.session, cache: cache),
                       outbox: try Outbox(directory: folder.appending(path: "outbox")),
                       drafts: DraftStore(directory: folder.appending(path: "drafts")))
    }

    @Test func cachedFeedIsProvisionalUntilThe304AndReentryUsesItsRevision() async throws {
        let folder = try temporaryFolder("cached-chat")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        var idle = try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)
        idle.content?.mids = ["cached-mid"]
        let path = "/app/v1/chat/example/web-a"
        await cache.store(try SHAFTJSON.encoder().encode(idle), etag: nil, for: path)
        let first = CacheGate()
        let later = CacheGate()
        let steps = Steps()
        let server = StubServer { _ in
            var response = StubServer.Response.notModified
            let gate = steps.next() == 1 ? first : later
            response.beforeReply = { await gate.hold() }
            return response
        }
        let store = try makeStore(server, folder: folder, cache: cache)
        let chat = store.chat("example", .thread("web-a"))
        try store.outbox.enqueue(OutgoingMessage(mid: "cached-mid", text: "pending", mode: .now, cid: "web-a"),
                                 to: "example")
        defer {
            chat.stop()
            Task { await first.release(); await later.release() }
        }
        chat.start()
        try #require(await eventually { await first.entered })
        #expect(chat.feed?.version == idle.version)
        #expect(chat.connection == .connecting && !chat.confirmed)
        #expect(!(await chat.markSeen()))
        #expect(store.outbox.entries.contains { $0.mid == "cached-mid" })
        #expect(server.requests.count == 1)
        #expect(server.requests.first?.query("since") == idle.version)
        await first.release()
        try #require(await eventually { await later.entered })
        #expect(chat.connection == .live && chat.confirmed)
        #expect(!store.outbox.entries.contains { $0.mid == "cached-mid" })
        chat.stop()
        chat.start()
        try #require(await eventually { server.requests.count >= 3 })
        #expect(server.requests[2].query("since") == idle.version)
        #expect(server.requests[2].query("wait") == "0")
    }

    /// A send leaves for the outbox whatever the server has answered: refusing it until then lost the tap, and offline
    /// every tap (review of the cache, 2026-12-18).
    @Test func aMessageIsSentFromACachedChat() async throws {
        let folder = try temporaryFolder("cached-send")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let server = StubServer { _ in .notModified }
        let store = try makeStore(server, folder: folder, cache: cache)
        let chat = store.chat("example", .thread("web-a"))
        chat.applyCachedFeed(try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle))
        #expect(chat.feed != nil && !chat.confirmed)
        chat.draft.text = "hello"
        _ = await chat.send()
        #expect(server.requests.contains { $0.path.hasSuffix("/send") })
        #expect(chat.draft.text.isEmpty)
    }

    /// The server confirms a kept feed by its version alone: what is kept must be all of it.
    @Test func aKeptFeedIsTheWholeFeed() throws {
        var feeds = 0
        for url in FixtureTests.fixtureFiles() {
            guard let feed = try? SHAFTJSON.decoder().decode(Feed.self, from: Data(contentsOf: url)),
                  feed.content != nil else { continue }
            feeds += 1
            let kept = try SHAFTJSON.decoder().decode(Feed.self, from: SHAFTJSON.encoder().encode(feed))
            #expect(kept == feed, "\(url.lastPathComponent)")
        }
        #expect(feeds > 0)
    }

    @Test func anUpdatedAppReadsNothingAnOlderBuildKept() async throws {
        let root = try temporaryFolder("cached-builds")
        defer { try? FileManager.default.removeItem(at: root) }
        let origin = try #require(URL(string: "https://example.ts.net:8444"))
        let old = ResponseCache.versioned(root: root, build: "1", origin: origin)
        await old.store(Data("old".utf8), etag: nil, for: "/x")
        #expect(await old.load("/x") != nil)
        let new = ResponseCache.versioned(root: root, build: "2", origin: origin)
        #expect(await new.load("/x") == nil)
        #expect(await old.load("/x") == nil)
    }

    /// Bug (2026-12-26): a test build of the Mac app emptied the installed app's cache at each start.
    @Test func aDevelopmentBuildKeepsItsOwnFolder() {
        #expect(ResponseCache.folder(bundle: "com.example.shaft") == "SHAFT/Responses")
        #expect(ResponseCache.folder(bundle: nil) == "SHAFT/Responses")
        #expect(ResponseCache.folder(bundle: "dev.try.shaft") == "SHAFT/dev.try.shaft/Responses")
    }

    @Test func aLateCacheCannotReplaceALiveFeed() throws {
        let folder = try temporaryFolder("late-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let server = StubServer { _ in .notModified }
        let store = try makeStore(server, folder: folder, cache: cache)
        let chat = store.chat("example", .thread("web-a"))
        let idle = try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)
        let live = try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.live)
        chat.apply(.feed(live))
        chat.applyCachedFeed(idle)
        #expect(chat.feed == live)
        #expect(chat.confirmed && chat.connection == .live)
    }

    @Test func runningReplyDoesNotReplaceIdleCache() async throws {
        let folder = try temporaryFolder("cached-running")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let server = StubServer { _ in .notModified }
        let store = try makeStore(server, folder: folder, cache: cache)
        let chat = store.chat("example", .thread("web-a"))
        let idle = try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)
        let live = try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.live)
        let path = "/app/v1/chat/example/web-a"
        chat.apply(.feed(idle))
        #expect(await eventually { await cache.load(path) != nil })
        chat.apply(.feed(live))
        let cached = await store.client.cachedValue(path, as: Feed.self)
        #expect(cached?.value.version == idle.version)
        #expect(cached?.value.reply == nil)
    }

    @Test func restoresProvisionalThreadsAndUnreadBeforeNetwork() async throws {
        let folder = try temporaryFolder("cached-sidebar")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        await cache.store(Data(NavigationTests.instances.utf8), etag: "list", for: "/app/v1/instances")
        await cache.store(Data(NavigationTests.threads.utf8), etag: nil, for: "/app/v1/threads/example")
        await cache.store(Data(UnreadTests.list.utf8), etag: nil, for: "/app/v1/unread")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances": return .notModified
            case "/app/v1/threads/example": return .json(200, NavigationTests.threads)
            default: return .json(200, #"{"conversations":[]}"#)
            }
        }
        let store = try makeStore(server, folder: folder, cache: cache)
        var badges: [Int] = []
        store.onBadge = { badges.append($0) }
        await store.restoreResponses()
        await store.unread.restore()
        #expect(store.loaded && store.instances.count == 1)
        #expect(store.threads("example")?.threads.count == 2)
        #expect(store.resolve("example", .thread("new")) == .thread("new"))
        #expect(badges.isEmpty)
        #expect(store.unread.conversations.count == 2)
        #expect(server.requests.isEmpty)
        await store.refresh()
        #expect(server.requests.first?.header("If-None-Match") == "list")
        #expect(badges == [1])
        store.stop() // This test checks the thread response, independently of prefetch.
        await store.refreshThreads("example")
        #expect(store.resolve("example", .thread("new")) == .earlier("new"))
    }

    /// A send on a chat drawn from the disk reads the threads of an instance deleted meanwhile: its 404 is not a
    /// server before threads, which would move Main's draft to the legacy chat for good (Grok review, 2026-12-18).
    @Test func aDeletedInstancesThreadsAreNotAServerBeforeThreads() async throws {
        let folder = try temporaryFolder("cached-deleted")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        await cache.store(Data(NavigationTests.instances.utf8), etag: "list", for: "/app/v1/instances")
        await cache.store(Data(NavigationTests.threads.utf8), etag: nil, for: "/app/v1/threads/example")
        let server = StubServer { _ in
            .json(404, #"{"error":{"code":"not_found","message":"No instance named example."}}"#)
        }
        let store = try makeStore(server, folder: folder, cache: cache)
        await store.restoreResponses()
        await store.refreshThreads("example")
        #expect(store.threadsState("example") != .unsupported)
        #expect(store.threadsError["example"]?.status == 404)
    }

    @Test func instanceAnswersRefreshTheSharedUnreadStoreWhenCountsMove() async throws {
        let folder = try temporaryFolder("cached-unread-refresh")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        await cache.store(Data(UnreadTests.list.utf8), etag: "unread", for: "/app/v1/unread")
        let first = CacheGate()
        let server = StubServer { request in
            if request.path == "/app/v1/instances" { return .json(200, NavigationTests.instances) }
            var response = StubServer.Response.notModified
            response.beforeReply = { await first.hold() }
            return response
        }
        let store = try makeStore(server, folder: folder, cache: cache)
        defer { store.stop(); Task { await first.release() } }
        await store.unread.restore()
        #expect(store.unread.conversations.count == 2)
        await store.refresh()
        try #require(await eventually { await first.entered })
        #expect(store.unread.conversations.count == 2)
        await first.release()
        try #require(await eventually { store.unread.loaded })
        let rows = NavigationTests.instances.replacingOccurrences(of: "\"unread\":true", with: "\"unread\":false")
        server.setAnswer { request in
            request.path == "/app/v1/instances"
                ? .json(200, rows)
                : .json(200, #"{"conversations":[]}"#)
        }
        await store.refresh()
        try #require(await eventually { store.unread.conversations.isEmpty })
        #expect(server.requests.filter { $0.path == "/app/v1/unread" }.count == 2)
    }

    @Test func prefetchChoosesUnreadThenNewestAndSkipsUnchangedRows() async throws {
        let folder = try temporaryFolder("cached-prefetch")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let server = StubServer { _ in .data(APIClientTests.idle) }
        let store = try makeStore(server, folder: folder, cache: cache)
        let rows = (1...6).map { number in
            ThreadRow(id: "web-\(number)", title: "\(number)", created: .distantPast,
                      last: Date(timeIntervalSince1970: Double(number)), line: "", state: "idle",
                      waiting: nil, unread: number == 1)
        }
        let threads = ThreadsResponse(threads: rows, from: FromRow(line: "", last: nil, unread: false))
        await store.prefetch("example", answer: threads)
        #expect(server.requests.map(\.path) == [1, 6, 5, 4].map { "/app/v1/chat/example/web-\($0)" })
        #expect(server.requests.allSatisfy { $0.query("wait") == "0" && $0.query("watch") == "0" })
        await store.prefetch("example", answer: threads)
        #expect(server.requests.count == 4)
        var moved = threads
        moved.threads[0].updated = Date(timeIntervalSince1970: 10)
        server.setAnswer { _ in .notModified }
        await store.prefetch("example", answer: moved)
        #expect(server.requests.count == 5)
        let request = try #require(server.requests.last)
        #expect(request.path == "/app/v1/chat/example/web-1")
        #expect(request.query("since") == (try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)).version)
    }

    @Test func prefetchLeavesPollingAndDormantChatStoresAlone() async throws {
        let folder = try temporaryFolder("cached-prefetch-polling")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        let gate = CacheGate()
        let server = StubServer { request in
            var response = StubServer.Response.data(APIClientTests.idle)
            if request.query("watch") == "1" { response.beforeReply = { await gate.hold() } }
            return response
        }
        let store = try makeStore(server, folder: folder, cache: cache)
        let active = store.chat("example", .thread("web-active"))
        let dormant = store.chat("example", .thread("web-dormant"))
        let rows = ["web-active", "web-dormant"].map {
            ThreadRow(id: $0, title: $0, created: .distantPast, last: nil, line: "", state: "idle",
                      waiting: nil, unread: true)
        }
        let threads = ThreadsResponse(threads: rows, from: FromRow(line: "", last: nil, unread: false))
        defer { active.stop(); Task { await gate.release() } }
        active.start()
        try #require(await eventually { await gate.entered })
        await store.prefetch("example", answer: threads)
        let prefetched = server.requests.filter { $0.query("watch") == "0" }
        #expect(prefetched.contains { $0.path == "/app/v1/chat/example/web-dormant" })
        #expect(!prefetched.contains { $0.path == "/app/v1/chat/example/web-active" })
        #expect(dormant.feed == nil)
        #expect(await cache.load("/app/v1/chat/example/web-dormant") != nil)
    }

    @Test func unpairWipesTheCache() async throws {
        let folder = try temporaryFolder("cached-unpair")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, #"{"said":"unpaired"}"#) }
        let pairing = PairingStore(store: MemoryCredentialStore(), session: server.session)
        let session = SHAFTSession(pairing: pairing, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")), session: server.session)
        #expect(await session.pair(credential: server.credential))
        let cache = try #require(session.store?.client.cache)
        await cache.store(Data("cached".utf8), etag: nil, for: "key")
        #expect(await cache.load("key") != nil)
        await session.unpair()
        let reopened = try ResponseCache.standard(origin: server.baseURL)
        #expect(await reopened.load("key") == nil)
        #expect(!session.isPaired)
    }
}

private actor CacheGate {
    private(set) var entered = false
    private var open = false
    private var holds: [CheckedContinuation<Void, Never>] = []

    func hold() async {
        entered = true
        if open { return }
        await withCheckedContinuation { holds.append($0) }
    }

    func release() {
        open = true
        for hold in holds { hold.resume() }
        holds.removeAll()
    }
}

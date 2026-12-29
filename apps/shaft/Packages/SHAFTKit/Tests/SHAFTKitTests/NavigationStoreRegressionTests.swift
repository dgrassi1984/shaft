import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct NavigationStoreRegressionTests {
    func makeStore(_ server: StubServer, folder: URL) throws -> InstancesStore {
        try NavigationTests().makeStore(server, folder: folder)
    }

    nonisolated static func answer(_ request: StubServer.Request) -> StubServer.Response {
        if request.path == "/app/v1/instances" { return .json(200, NavigationTests.instances) }
        if request.path.hasPrefix("/app/v1/notes/") { return .json(404, NavigationTests.absent) }
        return .json(200, NavigationTests.threads)
    }

    @Test func unknownMainAndThreadSaveAndQueueButUnsupportedCannotWrite() async throws {
        // Regression: offline launch lost Main drafts and refused sends as not paired.
        let folder = try temporaryFolder("unknown-targets")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let store = try makeStore(server, folder: folder)
        #expect(store.threadsState("example") == .unknown)
        for ref in [ChatRef.from, .thread("web-a")] {
            let chat = store.chat("example", ref)
            chat.draft.text = "Offline message"
            #expect(try store.drafts.load("example", cid: ref.draftKey).isEmpty)
            let result = await chat.send()
            guard case .failure(let error) = result else {
                Issue.record("Sent while offline")
                return
            }
            #expect(error != .notPaired)
            let entry = try #require(store.outbox.entries.first { $0.cid == ref.draftKey })
            #expect(entry.text == "Offline message")
            #expect(entry.state == .notSent)
            #expect(try store.drafts.load("example", cid: ref.draftKey).isEmpty)
        }
        #expect(store.outbox.entries.count == 2)
        try await Task.sleep(for: .milliseconds(650))
        #expect(try store.drafts.load("example", cid: "from").isEmpty)
        #expect(try store.drafts.load("example", cid: "web-a").isEmpty)

        server.setAnswer { request in
            request.path == "/app/v1/instances"
                ? .json(200, NavigationTests.instances) : .json(404, NavigationTests.absent)
        }
        await store.refresh()
        await store.refreshThreads("example")
        #expect(store.threadsState("example") == .unsupported)
        let entries = store.outbox.entries
        let requestCount = server.requests.count
        for ref in [ChatRef.from, .thread("web-a")] {
            let chat = store.chat("example", ref)
            chat.draft.text = "Still deciding the destination"
            #expect(try store.drafts.load("example", cid: ref.draftKey).isEmpty)
            #expect(!chat.attach(data: Data("x".utf8), name: "note.txt"))
            #expect(await chat.send() == .failure(.notPaired))
        }
        #expect(store.outbox.entries == entries)
        #expect(server.requests.count == requestCount)
    }

    @Test func legacyDetectionMovesMainDraftAndOutboxToCurrent() async throws {
        let folder = try temporaryFolder("legacy-main")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            request.path == "/app/v1/instances"
                ? .json(200, NavigationTests.instances) : .json(404, NavigationTests.absent)
        }
        let store = try makeStore(server, folder: folder)
        let file = try store.drafts.attach(data: Data("main file".utf8), name: "main.txt", for: "example", cid: "from")
        try store.drafts.save(Draft(text: "Main", attachments: [file]), for: "example", cid: "from")
        try store.drafts.save(Draft(text: "Legacy"), for: "example")
        let current = store.chat("example", .current)
        let main = store.chat("example", .from)
        main.draft.text = "Main plus typing"
        store.outbox.sender = RecordingSender(down: true)
        let message = OutgoingMessage(text: "Not sent", cid: "from")
        _ = await store.outbox.send(message, to: "example")
        await store.refresh()
        await store.refreshThreads("example")
        #expect(store.resolve("example", .from) == .current)
        #expect(current.draft.text == "Legacy\n\nMain plus typing")
        #expect(main.draft.isEmpty)
        #expect(try store.drafts.load("example", cid: "from").isEmpty)
        let kept = try #require(current.draft.attachments.first)
        #expect(try Data(contentsOf: store.drafts.fileURL(of: kept, for: "example")) == Data("main file".utf8))
        #expect(current.unsent.map(\.mid) == [message.mid])
        #expect(main.unsent.isEmpty)
        let reopened = try Outbox(directory: store.outbox.directory)
        #expect(reopened.entries.first?.cid == nil)
    }

    @Test func createdThreadWaitsForSuccessfulListAndEarlierPromotesWhenFound() async throws {
        let folder = try temporaryFolder("thread-settle")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        server.setAnswer { request in
            if request.path.hasSuffix("/new") {
                return .json(200, #"{"chat":{"id":"web-new","title":"New"},"said":"created"}"#)
            }
            throw StubServer.NetworkDown()
        }
        let created = try #require(await store.newThread("example"))
        #expect(store.resolve("example", created) == .thread("web-new"))
        #expect(store.resolve("example", .thread("web-a")) == .thread("web-a"))
        server.setAnswer { Self.answer($0) }
        await store.refreshThreads("example")
        #expect(store.resolve("example", created) == .earlier("web-new"))
        #expect(store.resolve("example", .earlier("web-a")) == .thread("web-a"))
    }

    @Test func staleInstancesResponseCannotChangeETagOrThreadReadRevision() async throws {
        let folder = try temporaryFolder("stale-instances")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path == "/app/v1/instances" {
                let body = NavigationTests.instances.replacingOccurrences(of: #""instances_rev":1"#, with: #""instances_rev":2"#)
                return .json(200, body, headers: ["ETag": "accepted"])
            }
            return Self.answer(request)
        }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        await store.refreshMovedThreads()
        let reads = server.requests.filter { $0.path == "/app/v1/threads/example" }.count
        server.setAnswer { request in
            if request.path == "/app/v1/instances" {
                return .json(200, NavigationTests.instances, headers: ["ETag": "stale"])
            }
            return Self.answer(request)
        }
        await store.refresh()
        await store.refreshMovedThreads()
        #expect(server.requests.filter { $0.path == "/app/v1/threads/example" }.count == reads)
        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(server.requests.last?.header("If-None-Match") == "accepted")
    }

    @Test func transientNotFoundKeepsLoadedThreadsAndSelection() async throws {
        let folder = try temporaryFolder("transient-threads")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        await store.refreshThreads("example")
        server.setAnswer { _ in .json(404, NavigationTests.absent) }
        await store.refreshThreads("example")
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])
        #expect(store.resolve("example", .thread("web-a")) == .thread("web-a"))
        #expect(store.threadsError["example"]?.status == 404)
        server.setAnswer { Self.answer($0) }
        await store.refreshMovedThreads()
        #expect(store.threadsError["example"] == nil)
        #expect(store.resolve("example", .thread("web-a")) == .thread("web-a"))
    }

    @Test func historicalDraftMergesWithoutLosingEitherDraftOrFiles() async throws {
        let folder = try temporaryFolder("historical-merge")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(StubServer { Self.answer($0) }, folder: folder)
        let oldFile = try store.drafts.attach(data: Data("old".utf8), name: "old.txt", for: "example")
        let newFile = try store.drafts.attach(data: Data("new".utf8), name: "new.txt", for: "example", cid: "web-b")
        try store.drafts.save(Draft(text: "Old", quotes: [Quote(quote: "old quote")], attachments: [oldFile]), for: "example")
        try store.drafts.save(Draft(text: "New", attachments: [newFile]), for: "example", cid: "web-b")
        let destination = store.chat("example", .thread("web-b"))
        destination.draft.text = "New with edits"
        await store.refreshThreads("example")
        #expect(destination.draft.text == "New with edits\n\nOld")
        #expect(destination.draft.quotes == [Quote(quote: "old quote")])
        #expect(destination.draft.attachments.count == 2)
        let bytes = try destination.draft.attachments.map {
            try Data(contentsOf: store.drafts.fileURL(of: $0, for: "example", cid: "web-b"))
        }
        #expect(bytes == [Data("new".utf8), Data("old".utf8)])
        #expect(try store.drafts.load("example").isEmpty)
        await store.refreshThreads("example")
        try await Task.sleep(for: .milliseconds(650))
        #expect(try store.drafts.load("example").isEmpty)
        #expect(try store.drafts.load("example", cid: "web-b") == destination.draft)
        #expect(destination.draft.text == "New with edits\n\nOld")
    }

    /// 2026-12-03: threads were hand-ordered; pins put one on top at once, and the server's answer (pinned first,
    /// then by last update) is the list.
    @Test func aPinMovesTheRowAtOnceThenTakesTheServersList() async throws {
        let folder = try temporaryFolder("pin-answer")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var held = StubServer.Response.json(200, """
        {"threads":[
        {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false,"pinned":true,
         "updated":"2026-11-10T10:00:00Z"},
        {"id":"web-unseen","title":"New elsewhere","created":"2026-11-10T11:00:00Z","line":"","state":"idle",
         "unread":false,"pinned":false,"updated":"2026-11-10T11:00:00Z"},
        {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false,"pinned":false,
         "updated":"2026-11-10T09:00:00Z"}],
        "from":{"line":"","last":null,"unread":false},"threads_rev":"content-2"}
        """)
        held.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let response = held
        server.setAnswer { request in
            if request.path.hasSuffix("/pin") { return response }
            throw StubServer.NetworkDown()
        }
        let pinning = Task { await store.setThreadPin("example", id: "web-b", pinned: true) }
        for await _ in began.stream { break }
        #expect(store.threads("example")?.threads.map(\.id) == ["web-b", "web-a"])     // at once, before the answer
        #expect(store.threads("example")?.threads.first?.isPinned == true)
        await store.refreshThreads("example")                                         // a poll meanwhile changes nothing
        #expect(store.threads("example")?.threads.map(\.id) == ["web-b", "web-a"])
        release.continuation.finish()
        await pinning.value
        #expect(store.threads("example")?.threads.map(\.id) == ["web-b", "web-unseen", "web-a"])
        #expect(store.resolve("example", .thread("web-a")) == .thread("web-a"))
    }

    /// 2026-12-15: after End the thread's sidebar row stayed until the threads list was read again, as if the close
    /// had not worked. It now goes at once, stays gone while a list read meanwhile still holds it, and comes back when
    /// the end is refused.
    @Test func anEndedThreadsRowGoesAtOnceAndComesBackWhenRefused() async throws {
        let folder = try temporaryFolder("end-at-once")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])

        // Refused: hidden while asked, back once the refusal lands.
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var refused = StubServer.Response.json(409, #"{"error":{"code":"replying","message":"Still replying"}}"#)
        refused.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let refusal = refused
        server.setAnswer { request in
            request.path.hasSuffix("/end") ? refusal : Self.answer(request)
        }
        let ending = Task { await store.chat("example", .thread("web-b")).end() }
        for await _ in began.stream { break }
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a"])          // at once, before the answer
        #expect(store.resolve("example", .thread("web-b")) == .thread("web-b"))     // still shown while asked
        await store.refreshThreads("example")                                     // a poll meanwhile keeps it gone
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a"])
        release.continuation.finish()
        #expect(await ending.value == false)
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])

        // Ended: gone at once and for good, even while the server still lists it.
        server.setAnswer { request in
            request.path.hasSuffix("/end")
                ? .json(200, #"{"said":"ended","chat":"web-b","file":null}"#) : Self.answer(request)
        }
        #expect(await store.chat("example", .thread("web-b")).end())
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a"])
        await store.refreshThreads("example")
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a"])
        server.setAnswer { request in
            guard request.path == "/app/v1/threads/example" else { return Self.answer(request) }
            return .json(200, """
            {"threads":[
            {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false}],
            "from":{"line":"","last":null,"unread":false},"threads_rev":"content-2"}
            """)
        }
        await store.refreshThreads("example")
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a"])
    }

    /// Review 2026-12-03: a pin answered late (another device unpinned meanwhile) installed the older list and marked
    /// the newer instance row read, so the newer list was never fetched. The pin now reads the list once more.
    @Test func aLatePinAnswerDoesNotHideANewerList() async throws {
        let folder = try temporaryFolder("pin-late")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        server.setAnswer { request in
            if request.path.hasSuffix("/pin") {
                return .json(200, """
                {"threads":[
                {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false,"pinned":true},
                {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false}],
                "from":{"line":"","last":null,"unread":false},"threads_rev":"content-2"}
                """)
            }
            if request.path == "/app/v1/threads/example" {
                return .json(200, """
                {"threads":[
                {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false},
                {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false}],
                "from":{"line":"","last":null,"unread":false},"threads_rev":"content-3"}
                """)
            }
            return Self.answer(request)
        }
        await store.setThreadPin("example", id: "web-b", pinned: true)
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])
        #expect(store.threads("example")?.threads.contains { $0.isPinned } == false)
    }

    @Test func anUnpinnedRowGoesBackAmongTheOthersByItsLastUpdate() {
        func row(_ id: String, _ hour: Int, pinned: Bool = false) -> ThreadRow {
            var r = ThreadRow(id: id, title: id, created: Date(timeIntervalSince1970: 0), last: nil, line: "",
                              state: "idle", waiting: nil, unread: false)
            r.pinned = pinned
            r.updated = Date(timeIntervalSince1970: TimeInterval(hour * 3600))
            return r
        }
        let rows = [row("p", 1, pinned: true), row("c", 5), row("b", 3), row("a", 1)]
        #expect(ThreadsResponse.unpinnedPlace(of: row("x", 4), in: rows) == 2)
        #expect(ThreadsResponse.unpinnedPlace(of: row("x", 9), in: rows) == 1)
        #expect(ThreadsResponse.unpinnedPlace(of: row("x", 0), in: rows) == 4)
    }

    /// 2026-12-04: the unpinned threads are moved by hand again (drag, Move Up/Down/to Top); pinned rows and an
    /// upcoming event's are not, and a drop below them goes to the top of the movable ones.
    @Test func handMovesStayAmongTheMovableThreads() {
        func row(_ id: String, movable: Bool) -> ThreadRow {
            var r = ThreadRow(id: id, title: id, created: Date(timeIntervalSince1970: 0), last: nil, line: "",
                              state: "idle", waiting: nil, unread: false)
            r.movable = movable
            r.pinned = !movable
            return r
        }
        let list = ThreadsResponse(threads: [row("p", movable: false), row("a", movable: true), row("b", movable: true),
                                             row("c", movable: true)], from: FromRow(line: "", last: nil, unread: false))
        #expect(list.movableIDs == ["a", "b", "c"])
        #expect(list.move("c", by: nil) == .init(id: "c", after: nil))
        #expect(list.move("c", by: -1) == .init(id: "c", after: "a"))
        #expect(list.move("a", by: 1) == .init(id: "a", after: "b"))
        #expect(list.move("a", by: -1) == nil)                         // already on top of the movable ones
        #expect(list.move("c", by: 1) == nil)
        #expect(list.move("p", by: 1) == nil)                          // a pinned row is not moved by hand
        // Drags go through ThreadGroups.drop (within one group): ThreadGroupsTests.
    }

    @Test func aHandMoveShowsAtOnceAndAsksTheServer() async throws {
        let folder = try temporaryFolder("hand-move")
        defer { try? FileManager.default.removeItem(at: folder) }
        let listed = """
        {"threads":[
        {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false,"movable":true},
        {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false,"movable":true}],
        "from":{"line":"","last":null,"unread":false},"threads_rev":"content-1","order":"updated"}
        """
        let moved = """
        {"threads":[
        {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false,"movable":true},
        {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false,"movable":true}],
        "from":{"line":"","last":null,"unread":false},"threads_rev":"content-2","order":"hand"}
        """
        let bodies = SentBodies()
        let server = StubServer { request in
            if request.path.hasSuffix("/move") || request.path.hasSuffix("/sort") {
                bodies.add(request.body)
                return .json(200, request.path.hasSuffix("/move") ? moved : listed)
            }
            if request.path == "/app/v1/threads/example" {
                return .json(200, bodies.count == 1 ? moved : listed)
            }
            return Self.answer(request)
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        #expect(store.threads("example")?.isHandOrdered == false)
        await store.moveThread("example", id: "web-a", after: nil)
        #expect(store.threads("example")?.threads.map(\.id) == ["web-a", "web-b"])
        #expect(store.threads("example")?.isHandOrdered == true)
        let sent = try #require(bodies.first.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any])
        #expect(bodies.count == 1 && sent["id"] as? String == "web-a" && sent["after"] is NSNull)
        await store.sortThreadsByUpdate("example")
        #expect(bodies.count == 2)
        #expect(store.threads("example")?.isHandOrdered == false)
        #expect(store.threads("example")?.threads.map(\.id) == ["web-b", "web-a"])
    }

    @Test func aThreadCreatedDuringAPinDoesNotSettleAgainstTheOldList() async throws {
        let folder = try temporaryFolder("create-during-pin")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { Self.answer($0) }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("example")
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var held = StubServer.Response.json(200, """
        {"threads":[
        {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":false,"pinned":true},
        {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false}],
        "from":{"line":"","last":null,"unread":false},"threads_rev":"content-2"}
        """)
        held.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let response = held
        server.setAnswer { request in
            if request.path.hasSuffix("/pin") { return response }
            if request.path.hasSuffix("/new") {
                return .json(200, #"{"chat":{"id":"web-new","title":"New"},"said":"created"}"#)
            }
            throw StubServer.NetworkDown()
        }
        let pinning = Task { await store.setThreadPin("example", id: "web-b", pinned: true) }
        for await _ in began.stream { break }
        let created = try #require(await store.newThread("example"))
        #expect(store.resolve("example", created) == .thread("web-new"))
        release.continuation.finish()
        await pinning.value
        #expect(store.resolve("example", created) == .thread("web-new"))
    }

    @Test func historicalMigrationRetriesAfterASkippedMove() async throws {
        let folder = try temporaryFolder("migration-retry")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(StubServer { Self.answer($0) }, folder: folder)
        try store.drafts.save(Draft(text: "Old"), for: "example")
        let blocked = store.drafts.directory.appending(path: "example@web-b.json")
        try Data("unreadable draft".utf8).write(to: blocked)
        await store.refreshThreads("example")
        #expect(try store.drafts.load("example").text == "Old")
        try FileManager.default.removeItem(at: blocked)
        await store.refreshThreads("example")
        #expect(try store.drafts.load("example").isEmpty)
        #expect(try store.drafts.load("example", cid: "web-b").text == "Old")
    }

}

/// The bodies a stub server was sent, in order.
private final class SentBodies: @unchecked Sendable {
    private let lock = NSLock()
    private var bodies: [Data] = []

    func add(_ body: Data) { lock.withLock { bodies.append(body) } }
    var count: Int { lock.withLock { bodies.count } }
    var first: Data? { lock.withLock { bodies.first } }
}

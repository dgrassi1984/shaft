import Foundation
import Observation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct StoresTests {
    func makeStore(_ server: StubServer, folder: URL) throws -> InstancesStore {
        InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                       drafts: DraftStore(directory: folder.appending(path: "drafts")))
    }

    @Test func sharedFoldersRequireAClient() async throws {
        let folder = try temporaryFolder("folders-client")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, "{}") }
        var owner: InstancesStore? = try makeStore(server, folder: folder)
        let chat = try #require(owner).chat("wisp")
        owner = nil
        await #expect(throws: APIError.notPaired) { try await chat.sharedFolders() }
    }

    /// Bug: a push left badge 1 on the icon while the app already had 0 unread.
    @Test func aStalePushBadgeIsClearedByEveryAnswerEvenWhenZeroIsUnchanged() async throws {
        let folder = try temporaryFolder("badge")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .notModified }
        let store = try makeStore(server, folder: folder)
        var reported: [Int] = []
        store.onBadge = { reported.append($0) }

        // A 304 before any count is known cannot confirm the initial zero.
        await store.refresh()
        #expect(reported.isEmpty)

        server.setAnswer { _ in
            .json(200, #"{"instances": [], "badge": 0}"#, headers: ["ETag": "\"zero\""])
        }
        await store.refresh()
        #expect(store.badge == 0)
        #expect(reported == [0])
        await store.refresh()
        #expect(reported == [0, 0])

        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(server.requests.last?.header("If-None-Match") == "\"zero\"")
        #expect(reported == [0, 0, 0])

        server.setAnswer { _ in .json(200, #"{"unread": false, "badge": 0}"#) }
        #expect(await store.markSeen("wisp", version: "shown"))
        #expect(store.badge == 0)
        #expect(reported == [0, 0, 0, 0])
    }

    @Test("A covered Mac window polls every 15 seconds and showing it wakes only one poll")
    func coveredWindowSlowsThePollAndShowingItWakesIt() async throws {
        let folder = try temporaryFolder("covered-list")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, #"{"instances": [], "badge": 0}"#) }
        let sleeps = Mutex<[Duration]>([])
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder),
                                   drafts: DraftStore(directory: folder), sleep: { delay in
            sleeps.withLock { $0.append(delay) }
            try await Task.sleep(for: .seconds(3600))
        })
        let release = AsyncStream<Void>.makeStream()
        defer { store.stop(); release.continuation.finish() }
        func listRequests() -> Int { server.requests.filter { $0.path == "/app/v1/instances" }.count }

        store.setWindowOnScreen(false)
        store.start()
        try #require(await eventually(within: .seconds(20)) { sleeps.withLock { $0 } == [.seconds(15)] })
        #expect(listRequests() == 1)

        let holdNext = Atomic(true)
        server.setAnswer { request in
            var answer = StubServer.Response.notModified
            if request.path == "/app/v1/instances", holdNext.exchange(false, ordering: .relaxed) {
                answer.beforeReply = { for await _ in release.stream { break } }
            }
            return answer
        }
        store.setWindowOnScreen(true)
        try #require(await eventually(within: .seconds(2)) { listRequests() == 2 })
        store.setWindowOnScreen(false)
        store.setWindowOnScreen(true)
        store.start()
        try await Task.sleep(for: .milliseconds(50))
        #expect(listRequests() == 2)

        release.continuation.finish()
        try #require(await eventually(within: .seconds(2)) { sleeps.withLock { $0 } == [.seconds(15), .seconds(4)] })
        #expect(listRequests() == 3)
        store.setWindowOnScreen(false)
        try #require(await eventually(within: .seconds(2)) {
            sleeps.withLock { $0 } == [.seconds(15), .seconds(4), .seconds(15)]
        })
        #expect(listRequests() == 3)
    }

    @Test("A closed Mac window still updates the Dock badge on a cached 304 and a changed 200")
    func coveredWindowKeepsReportingDockBadges() async throws {
        let folder = try temporaryFolder("covered-badge")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder.appending(path: "cache"))
        await cache.store(Data(#"{"instances":[],"badge":2}"#.utf8), etag: "cached", for: "/app/v1/instances")
        let first = Atomic(true)
        let server = StubServer { request in
            guard request.path == "/app/v1/instances" else { return .json(200, #"{"conversations":[]}"#) }
            return first.exchange(false, ordering: .relaxed) ? .notModified : .json(200, #"{"instances":[],"badge":3}"#)
        }
        let firstSleep = Atomic(true)
        let sleeps = Mutex<[Duration]>([])
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session, cache: cache),
                                   outbox: try Outbox(directory: folder), drafts: DraftStore(directory: folder),
                                   sleep: { delay in
            sleeps.withLock { $0.append(delay) }
            if !firstSleep.exchange(false, ordering: .relaxed) { try await Task.sleep(for: .seconds(3600)) }
        })
        defer { store.stop() }
        var reported: [Int] = []
        store.onBadge = { reported.append($0) }
        store.setWindowOnScreen(false)
        store.start()
        try #require(await eventually(within: .seconds(2)) { reported.count == 2 })
        #expect(reported == [2, 3])
        #expect(sleeps.withLock { $0.first } == .seconds(15))
        #expect(server.requests.first { $0.path == "/app/v1/instances" }?.header("If-None-Match") == "cached")
    }

    @Test("Unchanged list and note polls do not redraw SwiftUI while the Mac window is covered")
    func unchangedPollsDoNotNotifyListOrNotesObservers() async throws {
        let folder = try temporaryFolder("quiet-poll")
        defer { try? FileManager.default.removeItem(at: folder) }
        let list = #"{"instances":[],"badge":0}"#
        let notes = #"{"notes":[{"text":"First"}]}"#
        let server = StubServer { .json(200, $0.path == "/app/v1/instances" ? list : notes) }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        await store.refreshNotes("example")
        #expect(store.listRead.confirmed)
        #expect(store.notesRead["example"]?.confirmed == true)

        let rowsChanged = Atomic(false)
        let notesChanged = Atomic(false)
        let listReadChanged = Atomic(false)
        let notesReadChanged = Atomic(false)
        withObservationTracking {
            _ = (store.loaded, store.error, store.instances, store.paused, store.reminders, store.approvals,
                 store.meetings, store.waiting, store.pins, store.pinsSupported, store.docPinsSupported, store.badge)
        } onChange: { rowsChanged.store(true, ordering: .relaxed) }
        withObservationTracking { _ = store.pendingNotes["example"] }
        onChange: { notesChanged.store(true, ordering: .relaxed) }
        withObservationTracking { _ = store.listRead }
        onChange: { listReadChanged.store(true, ordering: .relaxed) }
        withObservationTracking { _ = store.notesRead["example"] }
        onChange: { notesReadChanged.store(true, ordering: .relaxed) }

        await store.refresh()
        await store.refreshNotes("example")
        server.setAnswer { $0.path == "/app/v1/instances" ? .notModified : .json(200, notes) }
        await store.refresh()
        await store.refreshNotes("example")
        #expect({ !rowsChanged.load(ordering: .relaxed) }())
        #expect({ !notesChanged.load(ordering: .relaxed) }())
        #expect({ !listReadChanged.load(ordering: .relaxed) }())
        #expect({ !notesReadChanged.load(ordering: .relaxed) }())

        server.setAnswer {
            $0.path == "/app/v1/instances"
                ? .json(200, NavigationTests.instances)
                : .json(200, #"{"notes":[{"text":"Second"}]}"#)
        }
        await store.refresh()
        await store.refreshNotes("example")
        #expect({ rowsChanged.load(ordering: .relaxed) }())
        #expect({ notesChanged.load(ordering: .relaxed) }())
        #expect({ !listReadChanged.load(ordering: .relaxed) }())
        #expect({ !notesReadChanged.load(ordering: .relaxed) }())

        server.setAnswer { _ in .json(500, #"{"error":{"code":"failed","message":"Unavailable"}}"#) }
        await store.refresh()
        await store.refreshNotes("example")
        #expect({ listReadChanged.load(ordering: .relaxed) }())
        #expect({ notesReadChanged.load(ordering: .relaxed) }())
        #expect(store.listRead.failure == "Unavailable")
        #expect(store.notesRead["example"]?.failure == "Unavailable")
    }

    /// Document pins (§10.5.2): Pin is offered once the server lists `sidebar_pins`, a document joins the artifacts in
    /// that one list, and unpinning one leaves the artifact of the same instance pinned.
    @Test func aDocumentPinJoinsTheArtifactsInTheSidebar() async throws {
        let folder = try temporaryFolder("doc-pins")
        defer { try? FileManager.default.removeItem(at: folder) }
        let board = #"{"kind": "artifact", "instance": "wisp", "slug": "board", "title": "Board", "version": "v2"}"#
        let plan = #"{"kind": "document", "instance": "wisp", "path": "q4/plan.md", "title": "plan.md"}"#
        let legacy = #"{"instance": "wisp", "slug": "board", "title": "Board", "version": "v2"}"#
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances":
                return .json(200, "{\"instances\": [], \"badge\": 0, \"pins\": [\(legacy)], \"sidebar_pins\": [\(board)]}")
            default:
                return .json(200, "{\"pins\": [\(legacy)], \"sidebar_pins\": [\(plan), \(board)]}")
            }
        }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        #expect(store.docPinsSupported && store.pinsSupported)
        #expect(!store.isPinned("wisp", document: "q4/plan.md"))
        #expect(await store.setDocPin("wisp", path: "q4/plan.md", pinned: true))
        #expect(store.pins.map(\.id) == ["wisp/doc:q4/plan.md", "wisp/board"])
        #expect(store.isPinned("wisp", document: "q4/plan.md"))
        #expect(!store.isPinned("wisp", slug: "q4/plan.md"))           // a document is never taken for an artifact
        let sent = try #require(server.requests.last)
        #expect(sent.path == "/app/v1/docs/wisp/pin")
        #expect(sent.json?["path"] as? String == "q4/plan.md")
        #expect(sent.json?["pinned"] as? Bool == true)

        server.setAnswer { request in
            request.path == "/app/v1/instances"
                ? .json(200, "{\"instances\": [], \"badge\": 0, \"pins\": [\(legacy)]}")
                : .json(200, "{\"pins\": [\(legacy)], \"sidebar_pins\": [\(board)]}")
        }
        #expect(await store.setPin(SidebarPin(instance: "wisp", document: "q4/plan.md"), pinned: false))
        #expect(store.pins.map(\.id) == ["wisp/board"])
        await store.refresh()                                           // a server before document pins: no Pin on them
        #expect(!store.docPinsSupported && store.pinsSupported)
        #expect(store.pins.map(\.kind) == [.artifact])
    }

    /// Pins (§10.9): the sidebar shows a pin at once, then the server's list; a refused pin puts the list back and says
    /// why; a server without pins offers none.
    @Test func aPinShowsAtOnceTakesTheServersListAndARefusalPutsItBack() async throws {
        let folder = try temporaryFolder("pins")
        defer { try? FileManager.default.removeItem(at: folder) }
        let board = #"{"instance": "wisp", "slug": "board", "title": "Board", "version": "v2"}"#
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances": return .json(200, #"{"instances": [], "badge": 0}"#)
            default: return .json(200, "{\"pins\": [\(board)]}")
            }
        }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        #expect(!store.pinsSupported)                  // a server before pins: no Pin offered
        #expect(store.pins.isEmpty)

        #expect(await store.setPin("wisp", slug: "board", title: "Board", version: "v1", pinned: true))
        #expect(store.pins == [SidebarPin(instance: "wisp", slug: "board", title: "Board", version: "v2")])
        #expect(store.isPinned("wisp", slug: "board"))
        let sent = try #require(server.requests.last)
        #expect(sent.path == "/app/v1/artifacts/wisp/pin")
        #expect(sent.json?["slug"] as? String == "board")
        #expect(sent.json?["pinned"] as? Bool == true)

        server.setAnswer { request in
            request.path == "/app/v1/instances"
                ? .json(200, "{\"instances\": [], \"badge\": 0, \"pins\": [\(board)]}")
                : .json(404, #"{"error": {"code": "not_found", "message": "wisp has no artifact gone."}}"#)
        }
        await store.refresh()
        #expect(store.pinsSupported)
        #expect(!(await store.setPin("wisp", slug: "gone", title: "Gone", version: "x", pinned: true)))
        #expect(store.pins.map(\.slug) == ["board"])         // put back as it was
        #expect(store.error?.message == "wisp has no artifact gone.")
    }

    /// Review 2026-11-30: two pins at once, the first refused after the second succeeded: putting the whole list back
    /// as it was before the first dropped the second from the sidebar. Only the refused pin goes back.
    @Test func aRefusedPinNeverUndoesAnotherThatSucceededMeanwhile() async throws {
        let folder = try temporaryFolder("pins-overlap")
        defer { try? FileManager.default.removeItem(at: folder) }
        let released = Atomic<Bool>(false)
        let server = StubServer { request in
            switch request.json?["slug"] as? String {
            case "a":
                var refused = StubServer.Response.json(404, #"{"error": {"code": "not_found", "message": "wisp has no artifact a."}}"#)
                refused.beforeReply = {        // held, without blocking B, until B has succeeded
                    while !released.load(ordering: .relaxed) { try? await Task.sleep(for: .milliseconds(5)) }
                }
                return refused
            case "b": return .json(200, #"{"pins": [{"instance": "wisp", "slug": "b", "title": "B", "version": "1"}]}"#)
            default: return .json(200, #"{"instances": [], "badge": 0, "pins": []}"#)
            }
        }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        let first = Task { await store.setPin("wisp", slug: "a", title: "A", version: "1", pinned: true) }
        while !server.requests.contains(where: { $0.json?["slug"] as? String == "a" }) {
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(await store.setPin("wisp", slug: "b", title: "B", version: "1", pinned: true))
        released.store(true, ordering: .relaxed)
        #expect(!(await first.value))
        #expect(store.pins.map(\.slug) == ["b"])
    }

    @Test func seenPostsTheVersionShownAndAStaleOneIsNotAnError() async throws {
        let folder = try temporaryFolder("stores")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/instances":
                return .json(200, fixtureText(try DecodingTests.fixture("instances")))
            default:
                return request.json?["version"] as? String == "9f2c4e1ab07d3c55"
                    ? .json(200, #"{"unread": false, "badge": 0}"#)
                    : .json(409, #"{"error": {"code": "stale_version", "message": "the chat moved", "version": "41d07be2c95a8f13"}}"#)
            }
        }
        let store = try makeStore(server, folder: folder)
        await store.refresh()
        #expect(store.badge == 1)
        #expect(store.row("wisp")?.unread == true)

        #expect(await store.markSeen("wisp", version: "old") == false)
        #expect(store.error == nil)
        #expect(store.row("wisp")?.unread == true)

        #expect(await store.markSeen("wisp", version: "9f2c4e1ab07d3c55"))
        #expect(store.badge == 0)
        #expect(store.row("wisp")?.unread == false)
        #expect(server.requests.last?.path == "/app/v1/chat/wisp/seen")
    }

    @Test func aListPollThatBeganBeforeSeenLandedDoesNotBringTheDotBack() async throws {
        let folder = try temporaryFolder("seen-poll")
        defer { try? FileManager.default.removeItem(at: folder) }
        let unread = fixtureText(try DecodingTests.fixture("instances"))
        let server = StubServer { _ in .json(200, unread, headers: ["ETag": "\"initial\""]) }
        let store = try makeStore(server, folder: folder)
        var badges: [Int] = []
        store.onBadge = { badges.append($0) }
        await store.refresh()
        #expect(store.row("wisp")?.unread == true)

        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var response = StubServer.Response.json(200, unread, headers: ["ETag": "\"dropped\""])
        response.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = response
        server.setAnswer { request in
            request.method == "GET" ? held : .json(200, #"{"unread": false, "badge": 0}"#)
        }
        let poll = Task { await store.refresh() }
        for await _ in began.stream { break }
        #expect(await store.markSeen("wisp", version: "shown"))
        release.continuation.yield(())
        await poll.value

        #expect(store.row("wisp")?.unread == false)
        #expect(store.badge == 0)
        #expect(badges == [1, 0])
        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(server.requests.last?.header("If-None-Match") == "\"initial\"")
        #expect(badges == [1, 0, 0])
    }

    @Test func aSeenThatFailedIsTriedAgainUntilItLands() async throws {
        let folder = try temporaryFolder("seen-retry")
        defer { try? FileManager.default.removeItem(at: folder) }
        let unread = fixtureText(try DecodingTests.fixture("instances"))
        let steps = Steps()
        let server = StubServer { request in
            if request.method == "GET" { return .json(200, unread) }
            if steps.next() == 1 { throw StubServer.NetworkDown() }
            return .json(200, #"{"unread": false, "badge": 0}"#)
        }
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")),
                                   sleep: { steps.sleep($0) })
        await store.refresh()
        let chat = store.chat("wisp")
        chat.apply(.feed(try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)))

        #expect(await chat.markSeenUntilDone())
        #expect(steps.sleeps == [.seconds(2)])
        #expect(store.row("wisp")?.unread == false)
        #expect(store.badge == 0)
        let posts = server.requests.filter { $0.method == "POST" }
        #expect(posts.count == 2)
        #expect(posts.allSatisfy { $0.path == "/app/v1/chat/wisp/seen" })
        let shown = try DecodingTests.revision("idle").version
        #expect(posts.allSatisfy { $0.json?["version"] as? String == shown })
    }

    @Test func markingSeenStopsWhenCancelled() async throws {
        let folder = try temporaryFolder("seen-cancel")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let steps = Steps()
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")),
                                   sleep: { duration in
                                       steps.sleep(duration)
                                       for await _ in release.stream {}
                                       try Task.checkCancellation()
                                   })
        let chat = store.chat("wisp")
        chat.apply(.feed(try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)))
        let finished = Flag()
        let task = Task {
            defer { finished.value = true }
            return await chat.markSeenUntilDone()
        }
        defer { task.cancel() }
        try #require(await eventually { !steps.sleeps.isEmpty })
        task.cancel()
        try #require(await eventually { finished.value })

        #expect(await task.value == false)
        #expect(steps.sleeps == [.seconds(2)])
        #expect(server.requests.count == 1)
        #expect(server.requests.first?.path == "/app/v1/chat/wisp/seen")
    }

    /// Bug: leaving a chat, or the Mac window losing focus, cancelled a seen request in flight, and the list showed
    /// "The operation couldn't be completed. (Swift.CancellationError error 1.)" above the instances.
    @Test func aSeenCancelledInFlightIsNotAnErrorOnTheList() async throws {
        let folder = try temporaryFolder("seen-cancel-in-flight")
        defer { try? FileManager.default.removeItem(at: folder) }
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var held = StubServer.Response.json(200, #"{"unread": false, "badge": 0}"#)
        held.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let reply = held
        let server = StubServer { _ in reply }
        let store = try makeStore(server, folder: folder)
        let chat = store.chat("wisp")
        chat.apply(.feed(try SHAFTJSON.decoder().decode(Feed.self, from: APIClientTests.idle)))
        let task = Task { await chat.markSeenUntilDone() }
        for await _ in began.stream { break }
        task.cancel()

        #expect(await task.value == false)
        #expect(store.error == nil, "a cancellation reached the list as \(String(describing: store.error?.message))")
        #expect(server.requests.count == 1)
    }

    /// A folder dropped, then its .zip: the first one's error stayed over the attached file.
    @Test func anAttachErrorLastsUntilTheNextAttachment() throws {
        let folder = try temporaryFolder("stores")
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try makeStore(StubServer { _ in throw StubServer.NetworkDown() }, folder: folder)
        let chat = store.chat("tundra", .from)
        chat.attachFailed("A folder cannot be attached.")
        #expect(chat.actionError?.message == "A folder cannot be attached.")
        chat.attachStarted()
        #expect(chat.actionError == nil)
    }

    @Test func aSendClearsTheDraftAndAFailureStaysInTheChatAsNotSent() async throws {
        let folder = try temporaryFolder("stores")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            throw StubServer.NetworkDown()
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        let file = try store.drafts.attach(data: Data("x".utf8), name: "note.txt", for: "tundra", cid: "from")
        chat.draft = Draft(text: "Rerun it", quotes: [Quote(quote: "Ship it?", answer: "Yes")], attachments: [file])
        #expect(try store.drafts.load("tundra", cid: "from").text == "Rerun it")

        let result = await chat.send(mode: .queue)
        guard case .failure = result else { Issue.record("the send did not fail"); return }
        #expect(chat.draft.isEmpty)
        #expect(try store.drafts.load("tundra", cid: "from").isEmpty)
        let unsent = try #require(chat.unsent.first)
        #expect(unsent.text == "Rerun it")
        #expect(unsent.mode == .queue)
        #expect(unsent.quotes == [Quote(quote: "Ship it?", answer: "Yes")])
        #expect(unsent.files.map(\.name) == ["note.txt"])
        #expect(unsent.state == .notSent)
    }

    @Test func theUnpairedAnswerTellsTheApp() async throws {
        let folder = try temporaryFolder("stores")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(401, #"{"error": {"code": "unpaired", "message": "Pair this device again."}}"#) }
        let store = try makeStore(server, folder: folder)
        var told = 0
        store.onUnpaired = { told += 1 }
        await store.refresh()
        #expect(told == 1)
        #expect(store.error?.isUnpaired == true)
    }
}

@MainActor
struct CycleRatingTests {
    nonisolated private static let kept = #"{"id":"rating","thumb":"down","reason":"More detail","pending":false}"#
    nonisolated private static let sent = """
        {"id":"sent-rating","thumb":"down","reason":"Show evidence","pending":false,
         "sent":{"ts":"2026-11-03T14:06:00+01:00","via":"inbox"}}
        """

    nonisolated private static func page(id: String = "current", date: String = "2026-11-03",
                                        rating: String = "null", next: String = "null") -> StubServer.Response {
        .json(200, """
            {"days":[{"date":"\(date)","skipped_lines":0,
                      "counts":{"cycles":1,"yes":0,"partial":0,"no":0,"none":1,"judged":0,"for_you":0},
                      "rows":[{"id":"\(id)","kind":"sleep","delivered":false,"rateable":true,"rating":\(rating)}]}],
             "next":\(next),"judge_error":""}
            """, headers: ["ETag": "\"page\""])
    }

    nonisolated private static func detail(_ rating: String) -> StubServer.Response {
        .json(200, """
            {"id":"current","kind":"sleep","did":{"tool_calls":0},"rateable":true,"rating":\(rating)}
            """)
    }

    private func answerFeedback(_ server: StubServer, rating: String, id: String) {
        server.setAnswer { request in
            if request.path == "/app/v1/feedback/example" {
                return .json(200, """
                    {"said":"Saved","id":"\(id)","rating":\(rating)}
                    """)
            }
            return Self.detail(rating)
        }
    }

    @Test func rateSendAndClearUpdateTheRowAndDetailInPlace() async {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/plan/example": return .notModified
            case "/app/v1/cycles/example/current": return Self.detail("null")
            default:
                if request.query("before") != nil { return Self.page(id: "earlier", date: "2026-11-02") }
                return Self.page(next: #""2026-11-02""#)
            }
        }
        let store = CyclesStore(client: server.client, instance: "example")
        await store.setFilter("short")
        await store.loadEarlier()
        await store.load("current")
        let initialCount = server.requests.count

        answerFeedback(server, rating: Self.kept, id: "rating")
        #expect(await store.rate(ts: "current", thumb: "down", reason: "More detail") == "rating")
        #expect(store.days.first?.rows.first?.rating?.id == "rating")
        #expect(store.open?.rating?.reason == "More detail")

        answerFeedback(server, rating: Self.sent, id: "sent-rating")
        #expect(await store.sendRating("rating", ts: "current", reason: "Show evidence") == "sent-rating")
        #expect(store.days.first?.rows.first?.rating?.sent?.via == "inbox")
        #expect(store.open?.rating?.id == "sent-rating")
        #expect(store.open?.rating?.pending == false)

        answerFeedback(server, rating: "null", id: "sent-rating")
        await store.clearRating("sent-rating", ts: "current")
        #expect(store.days.first?.rows.first?.rating == nil)
        #expect(store.open?.rating == nil)
        #expect(store.days.map { $0.rows.map(\.id) } == [["current"], ["earlier"]])
        #expect(store.filter == "short")
        #expect(store.ratingError == nil)

        let actions = Array(server.requests.dropFirst(initialCount))
        #expect(actions.map(\.path) == Array(repeating: "/app/v1/feedback/example", count: 3))
        #expect(store.ratingSaid == "Saved")
        let bodies = actions.filter { $0.method == "POST" }.compactMap { $0.json as? [String: String] }
        #expect(bodies == [
            ["op": "rate", "kind": "cycle", "ts": "current", "thumb": "down", "reason": "More detail"],
            ["op": "send", "id": "rating", "reason": "Show evidence"],
            ["op": "clear", "id": "sent-rating"],
        ])
    }

    @Test func oldServersCanOmitBothFeedbackFields() throws {
        let row = try SHAFTJSON.decoder().decode(CycleRow.self, from: Data("""
            {"id":"old","kind":"cycle","delivered":false}
            """.utf8))
        let detail = try SHAFTJSON.decoder().decode(CycleDetail.self, from: Data("""
            {"id":"old","kind":"cycle","did":{"tool_calls":0}}
            """.utf8))
        #expect(row.rateable == nil)
        #expect(row.rating == nil)
        #expect(detail.rateable == nil)
        #expect(detail.rating == nil)
    }

    @Test func aFailedWriteKeepsTheRatingAndASavedOneAsksForTheWholePageNext() async {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/plan/example": return .notModified
            case "/app/v1/cycles/example/current": return Self.detail(Self.kept)
            default: return Self.page(rating: Self.kept)
            }
        }
        let store = CyclesStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("current")
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Failed"}}"#) }

        #expect(await store.rate(ts: "current", thumb: "up") == nil)
        #expect(store.ratingError?.message == "Failed")
        #expect(store.days.first?.rows.first?.rating?.id == "rating")
        #expect(store.open?.rating?.id == "rating")
        #expect(server.requests.last?.path == "/app/v1/feedback/example")

        server.setAnswer { request in
            switch request.path {
            case "/app/v1/feedback/example": return .json(200, #"{"said":"Saved","id":"new","rating":{"id":"new","thumb":"up","reason":"","pending":false}}"#)
            case "/app/v1/cycles/example":
                return Self.page(rating: #"{"id":"new","thumb":"up","reason":"","pending":false}"#)
            case "/app/v1/plan/example": return .notModified
            default: return .json(500, #"{"error":{"code":"internal","message":"Read failed"}}"#)
            }
        }
        #expect(await store.rate(ts: "current", thumb: "up") == "new")
        #expect(store.ratingError == nil)
        #expect(store.days.first?.rows.first?.rating?.id == "new")
        #expect(store.open?.rating?.id == "new")
        await store.refresh()
        #expect(server.requests.last { $0.path == "/app/v1/cycles/example" }?.header("If-None-Match") == nil)
        #expect(store.days.first?.rows.first?.rating?.id == "new")
    }

    /// Bug: a rating saved while a reload was failing left the open cycle on "Updating…" for good.
    @Test func aReloadThatFailsAfterARatingSaysSo() async {
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer {
            began.continuation.finish()
            release.continuation.finish()
        }
        let server = StubServer { _ in Self.detail("null") }
        let store = CyclesStore(client: server.client, instance: "example")
        await store.load("current")
        server.setAnswer { request in
            if request.method == "POST" {
                return .json(200, #"{"said":"Saved","id":"rating","rating":\#(Self.kept)}"#)
            }
            var response = StubServer.Response.json(500, #"{"error":{"code":"internal","message":"Read failed"}}"#)
            response.beforeReply = {
                began.continuation.yield(())
                for await _ in release.stream { break }
            }
            return response
        }
        let load = Task { await store.load("current") }
        for await _ in began.stream { break }
        #expect(await store.rate(ts: "current", thumb: "down", reason: "More detail") == "rating")
        release.continuation.yield(())
        await load.value
        #expect(store.open?.rating?.id == "rating")
        #expect(store.detailRead.failure == "Read failed")
    }

    @Test func stalePageAndDetailCannotOverwriteASavedRating() async {
        let pageBegan = AsyncStream<Void>.makeStream()
        let detailBegan = AsyncStream<Void>.makeStream()
        let pageRelease = AsyncStream<Void>.makeStream()
        let detailRelease = AsyncStream<Void>.makeStream()
        let writeBegan = AsyncStream<Void>.makeStream()
        let writeRelease = AsyncStream<Void>.makeStream()
        defer {
            pageBegan.continuation.finish()
            detailBegan.continuation.finish()
            pageRelease.continuation.finish()
            detailRelease.continuation.finish()
            writeBegan.continuation.finish()
            writeRelease.continuation.finish()
        }
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/plan/example": return .notModified
            case "/app/v1/cycles/example/current":
                var response = Self.detail("null")
                response.beforeReply = {
                    detailBegan.continuation.yield(())
                    for await _ in detailRelease.stream { break }
                }
                return response
            default:
                var response = Self.page()
                response.beforeReply = {
                    pageBegan.continuation.yield(())
                    for await _ in pageRelease.stream { break }
                }
                return response
            }
        }
        let store = CyclesStore(client: server.client, instance: "example")
        let refresh = Task { await store.refresh() }
        let load = Task { await store.load("current") }
        for await _ in pageBegan.stream { break }
        for await _ in detailBegan.stream { break }
        server.setAnswer { request in
            guard request.method == "POST" else { return Self.detail(Self.kept) }
            var response = StubServer.Response.json(200, """
                {"said":"Saved","id":"rating","rating":\(Self.kept)}
                """)
            if request.json?["thumb"] as? String == "down" {
                response.beforeReply = {
                    writeBegan.continuation.yield(())
                    for await _ in writeRelease.stream { break }
                }
            }
            return response
        }
        let write = Task { await store.rate(ts: "current", thumb: "down", reason: "More detail") }
        for await _ in writeBegan.stream { break }
        #expect(store.ratingInFlight("current"))
        #expect(await store.rate(ts: "current", thumb: "up") == nil)
        #expect(server.requests.filter { $0.method == "POST" }.count == 1)
        writeRelease.continuation.yield(())
        #expect(await write.value == "rating")
        #expect(!store.ratingInFlight("current"))
        pageRelease.continuation.yield(())
        detailRelease.continuation.yield(())
        await refresh.value
        await load.value
        #expect(store.days.first?.rows.first?.rating?.id == "rating")
        #expect(store.open?.rating?.id == "rating")

        server.setAnswer { request in
            request.path == "/app/v1/plan/example" ? .notModified : Self.page(rating: Self.kept)
        }
        await store.refresh()
        #expect(server.requests.last { $0.path == "/app/v1/cycles/example" }?.header("If-None-Match") == nil)
    }
}

@MainActor
struct CyclesStoresTests {
    func server(next: String? = nil) throws -> StubServer {
        let plan = fixtureText(try DecodingTests.fixture("plan"))
        var page = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("cycles")) as? [String: Any])
        page["next"] = next.map { $0 as Any } ?? NSNull()
        let cycles = fixtureText(try JSONSerialization.data(withJSONObject: page))
        return StubServer { request in
            request.path == "/app/v1/plan/wisp"
                ? .json(200, plan, headers: ["ETag": "\"plan\""])
                : .json(200, cycles, headers: ["ETag": "\"page\""])
        }
    }

    /// Bug: the Cycles panel showed a spinner until the slow /plan answered, though the days were ready: refresh
    /// awaited the plan before asking for the days.
    @Test func theDaysShowWhileThePlanIsStillLoading() async throws {
        let plan = fixtureText(try DecodingTests.fixture("plan"))
        let cycles = fixtureText(try DecodingTests.fixture("cycles"))
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        var held = StubServer.Response.json(200, plan)
        held.beforeReply = { for await _ in release.stream { break } }
        let heldPlan = held
        let server = StubServer { request in
            request.path == "/app/v1/plan/wisp" ? heldPlan : .json(200, cycles)
        }
        let store = CyclesStore(client: server.client, instance: "wisp")
        let refresh = Task { await store.refresh() }
        try #require(await eventually { !store.days.isEmpty })
        #expect(store.plan == nil)
        #expect(!store.pageLoading)          // the panel's spinner waits on the page only
        #expect(store.pageLoaded)
        #expect(store.pageRead.confirmed)
        #expect(store.planRead.isPending(hasRows: false))
        release.continuation.yield(())
        await refresh.value
        #expect(store.plan != nil)
        #expect(store.error == nil)
    }

    /// Bug (review of the kept store): reopening a cycle whose reload failed showed the last copy, not the failure.
    @Test func aFailedReloadOfTheSameCycleDoesNotShowTheOldCopy() async throws {
        let detail = fixtureText(try DecodingTests.fixture("cycle"))
        let server = StubServer { _ in .json(200, detail) }
        let store = CyclesStore(client: server.client, instance: "wisp")
        let id = try #require((try JSONSerialization.jsonObject(with: DecodingTests.fixture("cycle")) as? [String: Any])?["id"] as? String)
        await store.load(id)
        #expect(store.open?.id == id)
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"boom"}}"#) }
        await store.load(id)
        #expect(store.open == nil)
        #expect(store.detailError != nil)
    }

    @Test func overlappingEarlierLoadsDoNotAppendTheSameDateTwice() async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var page = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("cycles")) as? [String: Any])
        var days = try #require(page["days"] as? [[String: Any]])
        days[0]["date"] = "2026-11-02"
        page["days"] = days
        var response = StubServer.Response.json(200, fixtureText(try JSONSerialization.data(withJSONObject: page)))
        response.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = response
        server.setAnswer { _ in held }
        let first = Task { await store.loadEarlier() }
        for await _ in began.stream { break }
        let secondBegan = AsyncStream<Void>.makeStream()
        defer { secondBegan.continuation.finish() }
        let second = Task {
            secondBegan.continuation.yield(())
            await store.loadEarlier()
        }
        for await _ in secondBegan.stream { break }
        // Let both requests finish if the bug sends the same cursor twice.
        release.continuation.finish()
        await first.value
        await second.value
        #expect(store.days.map(\.date) == ["2026-11-03", "2026-11-02"])
        #expect(server.requests.filter { $0.query("before") != nil }.count == 1)
        #expect(!store.loading)
    }

    @Test(arguments: [200, 500])
    func refreshMakesAHeldEarlierPageStaleWithoutDuplicatingDates(_ status: Int) async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let original = store.days
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var response = StubServer.Response.json(status, status == 200
            ? fixtureText(try DecodingTests.fixture("cycles"))
            : #"{"error":{"code":"internal","message":"Earlier failed"}}"#)
        response.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = response
        server.setAnswer { request in request.query("before") != nil ? held : .notModified }
        let earlier = Task { await store.loadEarlier() }
        for await _ in began.stream { break }
        await store.refresh()
        release.continuation.yield(())
        await earlier.value
        #expect(store.days == original)
        #expect(store.error == nil)
        #expect(!store.loading)
        server.setAnswer { _ in .notModified }
        await store.loadEarlier()
        #expect(server.requests.filter { $0.query("before") != nil }.count == 2)
    }

    @Test func changingFilterStartsLoadingBeforeClearingDays() async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        withObservationTracking {
            _ = store.days
        } onChange: {
            MainActor.assumeIsolated { #expect(store.loading) }
        }
        await store.setFilter("short")
    }

    @Test func anEarlierPageForThePreviousFilterIsDiscarded() async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var response = StubServer.Response.json(200, fixtureText(try DecodingTests.fixture("cycles")))
        response.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = response
        server.setAnswer { request in request.query("before") != nil ? held : .notModified }
        let earlier = Task { await store.loadEarlier() }
        for await _ in began.stream { break }
        await store.setFilter("short")
        release.continuation.yield(())
        await earlier.value
        #expect(store.filter == "short")
        #expect(store.days.isEmpty)
        #expect(store.next == nil)
    }

    @Test func refreshKeepsTheListOnA304() async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        #expect(store.days.count == 1)
        let days = store.days
        let plan = store.plan
        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(store.days == days)
        #expect(store.plan == plan)
        #expect(store.error == nil)
        #expect(store.loading == false)
        // The plan and the page go out side by side, in either order.
        #expect(Set(server.requests.suffix(2).map { $0.header("If-None-Match") }) == ["\"plan\"", "\"page\""])
    }

    @Test(arguments: [200, 500])
    func aStaleEarlierPageCannotFinishTheFilterRefresh(_ status: Int) async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let failure = #"{"error":{"code":"internal","message":"List failed"}}"#
        server.setAnswer { _ in .json(500, failure) }
        await store.refresh()
        #expect(store.error?.message == "List failed")

        let earlierBegan = AsyncStream<Void>.makeStream()
        let earlierRelease = AsyncStream<Void>.makeStream()
        let refreshBegan = AsyncStream<Void>.makeStream()
        let refreshRelease = AsyncStream<Void>.makeStream()
        defer {
            earlierBegan.continuation.finish(); earlierRelease.continuation.finish()
            refreshBegan.continuation.finish(); refreshRelease.continuation.finish()
        }
        var earlierResponse = StubServer.Response.json(
            status, status == 200 ? fixtureText(try DecodingTests.fixture("cycles"))
                : #"{"error":{"code":"internal","message":"Earlier failed"}}"#)
        earlierResponse.beforeReply = {
            earlierBegan.continuation.yield(())
            for await _ in earlierRelease.stream { break }
        }
        var refreshResponse = StubServer.Response.notModified
        refreshResponse.beforeReply = {
            refreshBegan.continuation.yield(())
            for await _ in refreshRelease.stream { break }
        }
        let heldEarlier = earlierResponse
        let heldRefresh = refreshResponse
        server.setAnswer { request in
            if request.query("before") != nil { return heldEarlier }
            return request.path == "/app/v1/plan/wisp" ? .notModified : heldRefresh
        }
        let earlier = Task { await store.loadEarlier() }
        for await _ in earlierBegan.stream { break }
        let refresh = Task { await store.setFilter("short") }
        for await _ in refreshBegan.stream { break }
        earlierRelease.continuation.yield(())
        await earlier.value
        #expect(store.loading)
        #expect(store.error == nil)     // the failure was the previous filter's
        #expect(store.days.isEmpty)
        #expect(store.next == nil)
        refreshRelease.continuation.yield(())
        await refresh.value
        #expect(store.loading == false)
        #expect(store.error == nil)
    }

    @Test func twoFilterChangesKeepOnlyTheNewestPage() async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var oldResponse = StubServer.Response.json(200,
            #"{"days":[],"next":"2026-11-01","judge_error":"old failure"}"#,
            headers: ["ETag": "\"old\""])
        oldResponse.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = oldResponse
        let newest = fixtureText(try DecodingTests.fixture("cycles"))
        server.setAnswer { request in
            if request.path == "/app/v1/plan/wisp" { return .notModified }
            if request.query("filter") == "short" { return held }
            return .json(200, newest, headers: ["ETag": "\"newest\""])
        }
        let older = Task { await store.setFilter("short") }
        for await _ in began.stream { break }
        await store.setFilter("delivered")
        release.continuation.yield(())
        await older.value
        #expect(store.filter == "delivered")
        #expect(store.days.map(\.date) == ["2026-11-03"])
        #expect(store.next == nil)
        #expect(store.judgeError.isEmpty)
        server.setAnswer { _ in .notModified }
        await store.refresh()
        #expect(server.requests.last { $0.path == "/app/v1/cycles/wisp" }?.header("If-None-Match") == "\"newest\"")
    }

    @Test(arguments: [200, 500], [false, true])
    func aStaleDetailLoadCannotChangeTheNewestSelection(_ status: Int, _ olderFinishesLast: Bool) async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Initial failed"}}"#) }
        await store.load("2026-11-03T13:00:00")
        #expect(store.detailError?.message == "Initial failed")

        let olderBegan = AsyncStream<Void>.makeStream()
        let olderRelease = AsyncStream<Void>.makeStream()
        let newerBegan = AsyncStream<Void>.makeStream()
        let newerRelease = AsyncStream<Void>.makeStream()
        defer {
            olderBegan.continuation.finish(); olderRelease.continuation.finish()
            newerBegan.continuation.finish(); newerRelease.continuation.finish()
        }
        let detail = fixtureText(try DecodingTests.fixture("cycle"))
        var olderResponse = StubServer.Response.json(status, status == 200 ? detail
            : #"{"error":{"code":"internal","message":"Older failed"}}"#)
        olderResponse.beforeReply = {
            olderBegan.continuation.yield(())
            for await _ in olderRelease.stream { break }
        }
        var newerResponse = StubServer.Response.json(200,
            detail.replacingOccurrences(of: "2026-11-03T13:58:40", with: "2026-11-03T14:00:00"))
        newerResponse.beforeReply = {
            newerBegan.continuation.yield(())
            for await _ in newerRelease.stream { break }
        }
        let heldOlder = olderResponse
        let heldNewer = newerResponse
        server.setAnswer { request in
            request.path.hasSuffix("2026-11-03T13:58:40") ? heldOlder : heldNewer
        }
        let older = Task { await store.load("2026-11-03T13:58:40") }
        for await _ in olderBegan.stream { break }
        let newer = Task { await store.load("2026-11-03T14:00:00") }
        for await _ in newerBegan.stream { break }
        #expect(store.detailLoading)
        if olderFinishesLast {
            newerRelease.continuation.yield(())
            await newer.value
            #expect(store.open?.id == "2026-11-03T14:00:00")
            olderRelease.continuation.yield(())
            await older.value
        } else {
            olderRelease.continuation.yield(())
            await older.value
            #expect(store.detailLoading)
            #expect(store.open == nil)
            #expect(store.detailError == nil)   // the failure was another cycle's
            newerRelease.continuation.yield(())
            await newer.value
        }
        #expect(store.open?.id == "2026-11-03T14:00:00")
        #expect(store.detailLoading == false)
        #expect(store.detailError == nil)
    }

    @Test func aFailedDetailLoadDoesNotChangeListState() async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        let began = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { began.continuation.finish(); release.continuation.finish() }
        var response = StubServer.Response.json(500,
            #"{"error":{"code":"internal","message":"Detail failed"}}"#)
        response.beforeReply = {
            began.continuation.yield(())
            for await _ in release.stream { break }
        }
        let held = response
        server.setAnswer { _ in held }
        let load = Task { await store.load("2026-11-03T13:58:40") }
        for await _ in began.stream { break }
        #expect(store.detailLoading)
        #expect(store.loading == false)
        #expect(store.error == nil)
        release.continuation.yield(())
        await load.value
        #expect(store.detailLoading == false)
        #expect(store.detailError?.message == "Detail failed")
        #expect(store.loading == false)
        #expect(store.error == nil)
    }

    @Test func aSuccessfulDetailLoadKeepsAListFailure() async throws {
        let server = try server()
        let store = CyclesStore(client: server.client, instance: "wisp")
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"List failed"}}"#) }
        await store.refresh()
        let detail = fixtureText(try DecodingTests.fixture("cycle"))
        server.setAnswer { _ in .json(200, detail) }
        await store.load("2026-11-03T13:58:40")
        #expect(store.open?.id == "2026-11-03T13:58:40")
        #expect(store.detailError == nil)
        #expect(store.error?.message == "List failed")
        #expect(store.loading == false)
    }

    @Test func loadEarlierAppendsAndAdvancesNext() async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let page = fixtureText(try DecodingTests.fixture("cycles"))
            .replacingOccurrences(of: "2026-11-03", with: "2026-11-02")
        server.setAnswer { _ in .json(200, page) }
        await store.loadEarlier()
        #expect(store.days.map(\.date) == ["2026-11-03", "2026-11-02"])
        #expect(store.next == nil)
        #expect(server.requests.last?.query("before") == "2026-11-02")
        #expect(server.requests.last?.header("If-None-Match") == nil)
        let count = server.requests.count
        await store.loadEarlier()
        #expect(server.requests.count == count)
    }

    @Test func setFilterSendsItAndClearsTheOldDays() async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        server.setAnswer { _ in .notModified }
        await store.setFilter("short")
        #expect(store.filter == "short")
        #expect(store.days.isEmpty)
        #expect(store.next == nil)
        #expect(store.error == nil)
        // The plan and the page go out side by side, in either order.
        let page = server.requests.last { $0.path == "/app/v1/cycles/wisp" }
        let plan = server.requests.last { $0.path == "/app/v1/plan/wisp" }
        #expect(page?.query("filter") == "short")
        #expect(page?.header("If-None-Match") == nil)
        #expect(plan?.header("If-None-Match") == "\"plan\"")
    }

    @Test func aFailureKeepsWhatIsShownAndSetsError() async throws {
        let server = try server(next: "2026-11-02")
        let store = CyclesStore(client: server.client, instance: "wisp")
        await store.refresh()
        let detail = fixtureText(try DecodingTests.fixture("cycle"))
        server.setAnswer { _ in .json(200, detail) }
        await store.load("2026-11-03T13:58:40")
        #expect(store.open?.id == "2026-11-03T13:58:40")
        #expect(server.requests.last?.path == "/app/v1/cycles/wisp/2026-11-03T13:58:40")
        #expect(server.requests.last?.header("If-None-Match") == nil)
        let plan = store.plan
        let days = store.days
        let open = store.open
        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Failed"}}"#) }
        await store.refresh()
        #expect(store.plan == plan)
        #expect(store.days == days)
        #expect(store.next == "2026-11-02")
        #expect(store.error?.status == 500)
        await store.loadEarlier()
        #expect(store.days == days)
        #expect(store.next == "2026-11-02")
        #expect(store.error?.status == 500)
        await store.load("2026-11-03T14:00:00")
        #expect(store.open == open)
        #expect(store.detailError?.status == 500)
        #expect(store.error?.status == 500)
        #expect(store.loading == false)
    }
}

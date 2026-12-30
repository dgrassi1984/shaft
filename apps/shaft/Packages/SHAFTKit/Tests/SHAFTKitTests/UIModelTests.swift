import Foundation
import Synchronization
import Testing
import UserNotifications
@testable import SHAFTKit

/// What the UI lanes draw from: the rows of a feed with their day separators, the text quotes become, the operator's
/// own text, the documents list and anchors, and the notification policy.
struct FeedRowsTests {
    func feed(_ name: String) throws -> Feed {
        try SHAFTJSON.decoder().decode(Feed.self, from: try DecodingTests.fixture(name))
    }

    @Test func dayRowsGoBeforeTheFirstItemOfEachDayInTheDevicesZone() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Rome")!
        var feed = try feed("idle")
        var content = try #require(feed.content)
        // Move the first item to the day before: two days, two separators.
        if case .user(var first) = content.items[0] {
            first.ts = first.ts.addingTimeInterval(-86_400)
            content.items[0] = .user(first)
        }
        feed.content = content
        let rows = FeedRows.rows(feed, calendar: calendar)
        let days = rows.compactMap { row -> Date? in if case .day(let d) = row { d } else { nil } }
        #expect(days.count == 2)
        #expect(rows.first?.id.hasPrefix("day-") == true)
        #expect(rows.dropFirst().first?.id == "u0")
        #expect(Set(rows.map(\.id)).count == rows.count)          // ids are unique: a list diffs on them
    }

    @Test func theReplyQueuedMessagesAndNotSentOnesFollowTheItems() throws {
        let feed = try feed("queued")                              // a reply going on, with a message queued after it
        let content = try #require(feed.content)
        let held = OutboxEntry(instance: "tundra", mid: content.mids[0], text: "arrived", mode: .now, quotes: [],
                               retryOf: nil, files: [], created: Date(), state: .sending, reason: nil)
        let lost = OutboxEntry(instance: "tundra", mid: "lost-1", text: "lost", mode: .now, quotes: [], retryOf: nil,
                               files: [], created: Date(), state: .notSent, reason: "offline")
        let ids = FeedRows.rows(feed, unsent: [held, lost]).map(\.id)
        let live = try #require(ids.firstIndex(of: "live"))
        #expect(ids[live + 1].hasPrefix("queue-"))
        #expect(ids.contains("unsent-lost-1"))
        #expect(!ids.contains("unsent-\(content.mids[0])"))          // the feed holds its mid: it arrived
        #expect(FeedRows.newestKey(feed) == "live")
    }

    @Test func anArchivedChatShowsNothingThatActs() throws {
        var feed = try feed("live")
        feed.content?.archived = true
        let ids = FeedRows.rows(feed).map(\.id)
        #expect(!ids.contains { $0.hasPrefix("queue-") })
    }

    @Test func arrivalsAreTheInstancesNewAnswersNotTheFirstLoadNorTheOperatorsOwn() throws {
        let idle = try feed("idle")
        #expect(FeedRows.arrivals(from: nil, to: idle).isEmpty)
        var older = idle
        older.content?.items.removeLast()                           // a3, the failed answer
        older.content?.items.removeLast()                           // u2
        let new = FeedRows.arrivals(from: older, to: idle)
        #expect(new.map(\.key) == ["a3"])
    }
}

struct QuoteTextTests {
    // The server's own cases (supervisor/tests/test_app_api.py, test_quotes_become_the_text_as_the_web_composer_writes_it).
    @Test func quotesBecomeTheTextAsTheServerWritesIt() {
        #expect(QuoteText.compose("Rerun it", quotes: []) == "Rerun it")
        #expect(QuoteText.compose(" and also ", quotes: [Quote(quote: " one\r\ntwo  \n")]) == "> one\n> two\n\nand also")
        #expect(QuoteText.compose("first", quotes: [Quote(quote: "a\n\nb", answer: " yes ", doc: "plan.md"),
                                                     Quote(quote: "c")])
                == "first\n\n> (from notes/docs/plan.md)\n> a\n>\n> b\n\nyes\n\n> c")
        #expect(QuoteText.compose("", quotes: [Quote(quote: "only")]) == "> only")
        #expect(QuoteText.compose("Rerun it", quotes: [Quote(quote: "Keep the lines?", answer: "Yes")])
                == "Rerun it\n\n> Keep the lines?\n\nYes")
    }

    @Test func theOperatorsTextIsQuotesCodeAndPlainText() {
        let blocks = OperatorText.blocks("> Ship it?\n>\n> today\n\nYes:\n```\nmake test\n```\ndone")
        #expect(blocks == [.quote("Ship it?\n\ntoday"), .text("Yes:"), .code("make test"), .text("done")])
        #expect(OperatorText.blocks("   > three spaces quote") == [.quote("three spaces quote")])
        #expect(OperatorText.blocks("    > four is text") == [.text("    > four is text")])
        #expect(OperatorText.blocks("") == [])
    }
}

struct DocsTreeTests {
    func entry(_ path: String, bytes: Int, minutes: Double, inChat: Bool = false, comments: Int = 0,
               favorite: Bool? = nil) -> DocEntry {
        DocEntry(path: path, bytes: bytes, mtime: Date(timeIntervalSince1970: minutes * 60), sha: "x", tooBig: false,
                 openComments: comments, inChat: inChat, favorite: favorite)
    }

    @Test func favoritesAreFlatAndSortByTheDisplayedPathSizeOrDate() {
        let docs = [entry("plans/deep/a.md", bytes: 10, minutes: 5, favorite: true),
                    entry("plans/other.md", bytes: 100, minutes: 9, favorite: false),
                    entry("ledger.md", bytes: 50, minutes: 1, favorite: true),
                    entry("old.md", bytes: 20, minutes: 2)]
        let names = DocsTree.favorites(docs, sort: .name, ascending: true)
        #expect(names.folders.isEmpty)
        #expect(names.docs.map(\.path) == ["ledger.md", "plans/deep/a.md"])
        #expect(DocsTree.favorites(docs, sort: .size).docs == names.docs)
        #expect(DocsTree.favorites(docs).docs == Array(names.docs.reversed()))
    }

    @Test func namesSortByTheShownTitle() {
        var renamed = entry("plans/z.md", bytes: 10, minutes: 1, favorite: true)
        renamed.title = "Alpha"
        let docs = [entry("plans/b.md", bytes: 10, minutes: 1, favorite: true), renamed]
        #expect(DocsTree.level(docs, in: "plans", sort: .name, ascending: true).docs.first?.path == renamed.path)
        #expect(DocsTree.favorites(docs, sort: .name, ascending: true).docs.first?.favoriteTitle == "plans/Alpha")
    }

    @Test func aLevelListsItsFoldersWithTheirTotalsThenItsDocuments() {
        let docs = [entry("ledger.md", bytes: 100, minutes: 5), entry("plans/q4.md", bytes: 50, minutes: 9, inChat: true),
                    entry("plans/deep/x.md", bytes: 10, minutes: 1, comments: 2), entry("zeta.md", bytes: 900, minutes: 2)]
        let top = DocsTree.level(docs, in: "")
        #expect(top.folders.map(\.name) == ["plans"])
        let plans = top.folders[0]
        #expect((plans.count, plans.bytes, plans.inChat, plans.openComments) == (2, 60, true, 2))
        #expect(top.docs.map(\.path) == ["ledger.md", "zeta.md"])                 // newest first by default
        #expect(DocsTree.level(docs, in: "", sort: .name, ascending: true).docs.map(\.path) == ["ledger.md", "zeta.md"])
        #expect(DocsTree.level(docs, in: "", sort: .size).docs.map(\.path) == ["zeta.md", "ledger.md"])
        let inner = DocsTree.level(docs, in: "plans")
        #expect(inner.folders.map(\.path) == ["plans/deep"])
        #expect(inner.docs.map(\.path) == ["plans/q4.md"])
        #expect(DocsTree.size(812) == "812 B")
        #expect(DocsTree.size(1536) == "1.5 KB")
    }

    @Test func anAnchorKeepsItsContextAndIsFoundAgainOrNot() throws {
        let text = "Net daily totals are rounded once, at the end. Totals are rounded once more."
        let range = (text as NSString).range(of: "rounded once")
        let anchor = try #require(Anchoring.anchor(in: text, range: range))
        #expect(anchor.exact == "rounded once")
        #expect(anchor.prefix == "Net daily totals are ")
        #expect(anchor.start == range.location)
        #expect(anchor.suffix.count == 32)
        // The second "rounded once" has another prefix: the anchor finds its own.
        #expect(Anchoring.locate(anchor, in: text) == range)
        #expect(Anchoring.locate(anchor, in: "Inserted. " + text)?.location == range.location + 10)
        #expect(Anchoring.locate(anchor, in: "Nothing of it here.") == nil)
        #expect(Anchoring.anchor(in: text, range: NSRange(location: 3, length: 0)) == nil)
    }
}

@MainActor
struct CommentRoutingTests {
    /// Bug: comments from the side panel went to Main even when a chat thread was open.
    @Test(arguments: ["web-3f9a1c0d7e2b4a65" as String?, nil])
    func commentWritesSendTheOpenConversation(_ cid: String?) async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/tundra/doc":
                return .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
            case "/app/v1/docs/tundra":
                return .json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
            case "/app/v1/artifacts/tundra/page":
                return .json(200, fixtureText(try DecodingTests.fixture("artifact-page")))
            case "/app/v1/artifacts/tundra":
                return .json(200, #"{"dir":"notes/artifacts","artifacts":[]}"#)
            case "/app/v1/docs/tundra/comment", "/app/v1/docs/tundra/comment/send":
                return .json(200, #"{"said":"sent","thread":"c1"}"#)
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }
        let documents = DocumentsStore(client: server.client, instance: "tundra", cid: cid)
        let artifacts = ArtifactsStore(client: server.client, instance: "tundra", cid: cid)
        await documents.load("ledger.md")
        await artifacts.load("ledger-board")
        let stores: [any CommentWriting] = [documents, artifacts]
        for store in stores {
            #expect(await store.comment(anchor: nil, text: "Clarify this", send: .now, pid: "p-0000000000000001"))
            #expect(await store.reply(thread: "c1", text: "A follow-up", send: .cycle, pid: "p-0000000000000002"))
            #expect(await store.sendPost(pid: "p-0000000000000003", when: .now))
        }
        let posts = server.requests.filter { $0.method == "POST" }
        let comment = "/app/v1/docs/tundra/comment"
        #expect(posts.map(\.path) == [comment, comment, comment + "/send", comment, comment, comment + "/send"])
        for post in posts {
            let body = try #require(post.json)
            if let cid {
                #expect(body["cid"] as? String == cid)
            } else {
                #expect(!body.keys.contains("cid"))
            }
        }
    }

    @Test func commentResponseAndThreadRowDecodeOptionalRoutingFields() throws {
        let decoder = SHAFTJSON.decoder()
        let withThread = try decoder.decode(CommentResponse.self, from: Data(#"{"said":"sent","thread":"c1","chat":"art-1"}"#.utf8))
        #expect(withThread.chat == "art-1")
        let withFrom = try decoder.decode(CommentResponse.self, from: Data(#"{"said":"sent","thread":"c1","chat":"from"}"#.utf8))
        #expect(withFrom.chat == "from")
        let withNull = try decoder.decode(CommentResponse.self, from: Data(#"{"said":"kept","thread":"c1","chat":null}"#.utf8))
        #expect(withNull.chat == nil)
        let withoutChat = try decoder.decode(CommentResponse.self, from: Data(#"{"said":"sent","thread":"c1"}"#.utf8))
        #expect(withoutChat.chat == nil)

        let base = #""id":"t1","title":"Board","created":"2026-11-28T18:00:00+01:00","last":null,"line":"","state":"idle","waiting":null,"unread":false"#
        let withArtifact = try decoder.decode(ThreadRow.self, from: Data("{\(base),\"artifact\":\"ledger-board\"}".utf8))
        #expect(withArtifact.artifact == "ledger-board")
        let withNullArtifact = try decoder.decode(ThreadRow.self, from: Data("{\(base),\"artifact\":null}".utf8))
        #expect(withNullArtifact.artifact == nil)
        let withoutArtifact = try decoder.decode(ThreadRow.self, from: Data("{\(base)}".utf8))
        #expect(withoutArtifact.artifact == nil)
    }

    @Test func artifactCommentFollowsDifferentChatAndIgnoresSameOrAbsent() async throws {
        let nextChat = Mutex<String?>(nil)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/artifacts/tundra/page":
                return .json(200, fixtureText(try DecodingTests.fixture("artifact-page")))
            case "/app/v1/artifacts/tundra":
                return .json(200, #"{"dir":"notes/artifacts","artifacts":[]}"#)
            case "/app/v1/docs/tundra/comment", "/app/v1/docs/tundra/comment/send":
                if let chat = nextChat.withLock({ $0 }) {
                    return .json(200, #"{"said":"sent","thread":"c1","chat":"\#(chat)"}"#)
                }
                return .json(200, #"{"said":"kept","thread":"c1","chat":null}"#)
            default:
                return .json(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }

        let store = ArtifactsStore(client: server.client, instance: "tundra", cid: nil)
        await store.load("ledger-board")

        // From Main (cid == nil): routed to a dedicated artifact thread -> followChat is set for comment/reply/sendPost.
        nextChat.withLock { $0 = "art-thread" }
        #expect(await store.comment(anchor: nil, text: "Check", send: .now, pid: "p-0000000000000011"))
        #expect(store.followChat == ArtifactsStore.FollowChat(chat: "art-thread", slug: "ledger-board"))
        #expect(store.followChat?.ref == .thread("art-thread"))
        store.followChat = nil

        #expect(await store.reply(thread: "c1", text: "More", send: .cycle, pid: "p-0000000000000012"))
        #expect(store.followChat == ArtifactsStore.FollowChat(chat: "art-thread", slug: "ledger-board"))
        store.followChat = nil

        #expect(await store.sendPost(pid: "p-0000000000000013", when: .now))
        #expect(store.followChat == ArtifactsStore.FollowChat(chat: "art-thread", slug: "ledger-board"))
        store.followChat = nil

        // From Main (cid == nil or "from") to Main ("from"): same conversation -> no follow.
        nextChat.withLock { $0 = "from" }
        #expect(await store.comment(anchor: nil, text: "Same", send: .now, pid: "p-0000000000000014"))
        #expect(store.followChat == nil)
        store.cid = ChatRef.fromID
        #expect(await store.comment(anchor: nil, text: "Same explicit", send: .now, pid: "p-0000000000000015"))
        #expect(store.followChat == nil)

        // From another thread to Main ("from"): differs -> follow to Main.
        store.cid = "other-thread"
        #expect(await store.comment(anchor: nil, text: "To main", send: .now, pid: "p-0000000000000016"))
        #expect(store.followChat == ArtifactsStore.FollowChat(chat: "from", slug: "ledger-board"))
        #expect(store.followChat?.ref == .from)
        store.followChat = nil

        // Already in the target thread: equal -> no follow.
        store.cid = "art-thread"
        nextChat.withLock { $0 = "art-thread" }
        #expect(await store.comment(anchor: nil, text: "Already here", send: .now, pid: "p-0000000000000017"))
        #expect(store.followChat == nil)

        // Kept unsent (chat: null): no follow.
        store.cid = nil
        nextChat.withLock { $0 = nil }
        #expect(await store.comment(anchor: nil, text: "Kept", send: .keep, pid: "p-0000000000000018"))
        #expect(store.followChat == nil)
    }

    @Test func adoptThreadKeepsServerCreatedThreadOpenBeforeRefreshLands() async throws {
        let folder = try temporaryFolder("adopt-thread")
        defer { try? FileManager.default.removeItem(at: folder) }
        let includeNew = Atomic(false)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/threads/tundra":
                let threads = includeNew.load(ordering: .relaxed)
                    ? #"[{"id":"art-new","title":"Board","created":"2026-11-28T18:00:00+01:00","last":null,"line":"","state":"idle","waiting":null,"unread":false,"artifact":"ledger-board"}]"#
                    : "[]"
                return .json(200, #"{"threads":\#(threads),"from":{"line":"","last":null,"unread":false}}"#)
            default:
                return .json(200, "{}")
            }
        }
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        await store.refreshThreads("tundra")
        #expect(store.resolve("tundra", .thread("art-new")) == .earlier("art-new"))
        includeNew.store(true, ordering: .relaxed)
        store.adoptThread("tundra", .thread("art-new"))
        #expect(store.resolve("tundra", .thread("art-new")) == .thread("art-new"))
    }
}

@MainActor
struct DocumentsStoreTests {
    nonisolated private static let renameList = #"{"dir":"notes/docs","max_bytes":262144,"docs":[{"path":"plan.md","bytes":10,"mtime":"2026-11-28T18:00:00+01:00","sha":"v1","too_big":false,"open_comments":0,"in_chat":false}]}"#
    nonisolated private static let renamePage = #"{"path":"plan.md","text":"Plan","sha":"v1","in_chat":false,"threads":[]}"#

    @Test func renameCapabilityAndOldServerTitles() throws {
        let decoder = SHAFTJSON.decoder()
        let old = try decoder.decode(DocsList.self, from: Data(Self.renameList.utf8))
        #expect(!old.canRename)
        #expect(old.docs.first?.title == "plan.md")
        let enabled = #"{"dir":"notes/docs","max_bytes":262144,"can_rename":true,"docs":[]}"#
        #expect(try decoder.decode(DocsList.self, from: Data(enabled.utf8)).canRename)
        #expect(try decoder.decode(DocumentDetail.self, from: Data(Self.renamePage.utf8)).title == "plan.md")
    }

    @Test func aRefusedRenameKeepsTheTitle() async {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/example": return .json(200, Self.renameList)
            case "/app/v1/docs/example/doc": return .json(200, Self.renamePage)
            default: return .json(404, #"{"error":{"code":"not_found","message":"Document not found."}}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("plan.md")
        #expect(!(await store.rename("plan.md", title: "New plan")))
        #expect(store.error?.status == 404)
        #expect(store.error?.code == "not_found")
        #expect(store.list?.docs.first?.title == "plan.md")
        #expect(store.open?.title == "plan.md")
    }

    @Test(arguments: [true, false])
    func renameSurvivesOlderListAndDocumentReads(load: Bool) async throws {
        let release = AsyncStream<Void>.makeStream()
        let releasePage = AsyncStream<Void>.makeStream()
        defer {
            release.continuation.finish()
            releasePage.continuation.finish()
        }
        let hold = Atomic(false)
        let pending = Atomic(0)
        let server = StubServer { request in
            let body: String
            switch request.path {
            case "/app/v1/docs/example": body = Self.renameList
            case "/app/v1/docs/example/doc": body = Self.renamePage
            case "/app/v1/docs/example/rename":
                return .json(200, #"{"said":"Renamed to Plan.","path":"plan.md","title":"Plan","pins":[],"sidebar_pins":[]}"#)
            default: return .json(404, "{}")
            }
            var response = StubServer.Response.json(200, body)
            if hold.load(ordering: .relaxed) {
                let stream = request.path.hasSuffix("/doc") ? releasePage.stream : release.stream
                response.beforeReply = {
                    _ = pending.wrappingAdd(1, ordering: .relaxed)
                    for await _ in stream { break }
                }
            }
            return response
        }
        let store = DocumentsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("plan.md")
        hold.store(true, ordering: .relaxed)
        let list = Task { await store.refreshList() }
        let page = Task {
            if load { await store.load("plan.md") }
            else { await store.followDocument("plan.md") }
        }
        try #require(await eventually { pending.load(ordering: .relaxed) >= 2 })
        try #require(pending.load(ordering: .relaxed) == 2)
        #expect(await store.rename("plan.md", title: "Plan"))
        release.continuation.finish()
        releasePage.continuation.finish()
        await list.value
        await page.value
        #expect(store.list?.docs.first?.title == "Plan")
        #expect(store.open?.title == "Plan")
        #expect(store.open?.sha == "v1")
    }

    @Test func aTooBigDocumentCanBeRenamed() async {
        let listing = Self.renameList.replacingOccurrences(of: #""too_big":false"#, with: #""too_big":true"#)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/example": return .json(200, listing)
            case "/app/v1/docs/example/doc":
                return .json(409, #"{"error":{"code":"too_big","message":"Too big to show."}}"#)
            case "/app/v1/docs/example/rename":
                return .json(200, #"{"said":"Renamed to Plan.","path":"plan.md","title":"Plan","pins":[],"sidebar_pins":[]}"#)
            default: return .json(404, "{}")
            }
        }
        let store = DocumentsStore(client: server.client, instance: "example")
        await store.refresh()
        await store.load("plan.md")
        #expect(store.error?.code == "too_big")
        #expect(await store.rename("plan.md", title: "Plan"))
        #expect(store.list?.docs.first?.title == "Plan")
        #expect(store.open == nil)
        #expect(store.error?.code == "too_big")
    }

    @Test func aFavoriteSurvivesPollingAndARefusalRollsBackOnlyItsRow() async throws {
        let released = Atomic(false)
        defer { released.store(true, ordering: .relaxed) }
        let listing = fixtureText(try DecodingTests.fixture("docs"))
        let server = StubServer { request in
            guard request.path == "/app/v1/docs/example/favorite" else { return .json(200, listing) }
            if request.json?["path"] as? String == "ledger.md" {
                return .json(200, #"{"path":"ledger.md","favorite":false}"#)
            }
            var refused = StubServer.Response.json(404, #"{"error":{"code":"not_found","message":"Document not found."}}"#)
            refused.beforeReply = {
                while !released.load(ordering: .relaxed) { try? await Task.sleep(for: .milliseconds(5)) }
            }
            return refused
        }
        let store = DocumentsStore(client: server.client, instance: "example")
        await store.refresh()
        let pending = Task { await store.setFavorite(path: "reports/october.md", on: true) }
        try #require(await eventually { server.requests.last?.method == "POST" })
        let request = try #require(server.requests.last)
        #expect(request.path == "/app/v1/docs/example/favorite")
        #expect(request.method == "POST")
        #expect(request.json?["path"] as? String == "reports/october.md")
        #expect(request.json?["favorite"] as? Bool == true)
        #expect(store.list?.docs.map(\.favorite) == [true, true])
        await store.refreshList()
        #expect(store.list?.docs.map(\.favorite) == [true, true])
        #expect(await store.setFavorite(path: "ledger.md", on: false) == nil)
        released.store(true, ordering: .relaxed)
        #expect(await pending.value?.code == "not_found")
        #expect(store.error?.message == "Document not found.")
        #expect(store.list?.docs.map(\.favorite) == [false, false])
    }

    @Test func versionsAndSuggestionsDecodeAcrossServerVersions() throws {
        let decoder = SHAFTJSON.decoder()
        let current = try DecodingTests.fixture("doc-comments")
        let detail = try decoder.decode(DocumentDetail.self, from: current)
        #expect(detail.history)
        let suggestions = try #require(detail.threads.first?.posts.last?.suggestions)
        #expect(suggestions.map(\.state) == ["open", "rejected"])
        #expect(suggestions.map { $0.diff.map(\.op) } == [["-", "+"], ["=", "-"]])
        #expect(suggestions.first?.applies == true)

        var old = try #require(JSONSerialization.jsonObject(with: current) as? [String: Any])
        old.removeValue(forKey: "history")
        let threads = try #require(old["threads"] as? [[String: Any]])
        old["threads"] = try threads.map { thread in
            var older = thread
            let posts = try #require(thread["posts"] as? [[String: Any]])
            older["posts"] = posts.map { $0.filter { $0.key != "suggestions" } }
            return older
        }
        let older = try decoder.decode(DocumentDetail.self, from: JSONSerialization.data(withJSONObject: old))
        #expect(!older.history)
        #expect(older.threads.flatMap(\.posts).allSatisfy { $0.suggestions.isEmpty })

        let newer = fixtureText(current)
            .replacingOccurrences(of: #""state": "open","#, with: #""state": "deferred","#)
            .replacingOccurrences(of: #""=""#, with: #""~""#)
        let future = try decoder.decode(DocumentDetail.self, from: Data(newer.utf8))
        #expect(future.threads.first?.posts.last?.suggestions.first?.state == "deferred")
        #expect(future.threads.first?.posts.last?.suggestions.last?.diff.map(\.op) == ["~", "-"])

        let rows = try decoder.decode(DocumentVersions.self, from: DecodingTests.fixture("doc-versions")).versions
        let version = try decoder.decode(DocumentVersionDetail.self, from: DecodingTests.fixture("doc-version"))
        #expect(rows.map(\.id) == [2, 1])
        #expect(version.version == rows.first)
        #expect(version.path == "ledger.md")
        #expect(!version.first && version.changes.contains("+Net daily totals"))
    }

    @Test func acceptingSeveralSuggestionsPostsOnceAndReloadsTheDocument() async throws {
        let detail = fixtureText(try DecodingTests.fixture("doc-comments"))
        let accepted = detail.replacingOccurrences(of: "rounded once, at the end", with: "rounded after summing")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/example/suggestion":
                return .json(200, #"{"said":"Accepted suggestions.","threads":["c3"]}"#)
            case "/app/v1/docs/example/doc":
                return .json(200, accepted)
            default:
                return .json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "example", cid: "conversation")
        let items = [SuggestionItem(pid: "p-first", n: 0), SuggestionItem(pid: "p-second", n: 2)]
        #expect(await store.decideSuggestions(path: "ledger.md", items: items, action: .accept))
        #expect(!store.loading && store.error == nil)
        #expect(store.said == "Accepted suggestions.")
        #expect(store.open?.text.contains("rounded after summing") == true)
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/docs/example/suggestion")
        #expect(request.json?["doc"] as? String == "ledger.md")
        #expect(request.json?["action"] as? String == "accept")
        #expect(request.json?["cid"] as? String == "conversation")
        let posted = try #require(request.json?["items"] as? [[String: Any]])
        #expect(posted.compactMap { $0["pid"] as? String } == items.map(\.pid))
        #expect(posted.compactMap { $0["n"] as? Int } == items.map(\.n))
        #expect(server.requests.dropFirst().first?.query("cid") == "conversation")
    }

    @Test(arguments: ["stale", "refused"])
    func aSuggestionConflictReloadsAndKeepsTheServerMessage(_ code: String) async throws {
        let detail = fixtureText(try DecodingTests.fixture("doc-comments"))
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/example/suggestion":
                return .json(409, """
                    {"error":{"code":"\(code)","message":"The text changed."}}
                    """)
            default:
                return .json(200, detail)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "example")
        let item = SuggestionItem(pid: "p-first", n: 0)
        #expect(await store.decideSuggestions(path: "ledger.md", items: [item], action: .reject) == false)
        #expect(!store.loading)
        #expect(store.error?.code == code && store.error?.message == "The text changed.")
        #expect(store.open?.path == "ledger.md")
        #expect(server.requests.first?.json?["action"] as? String == "reject")
        await store.followDocument("ledger.md")
        #expect(store.error?.code == code)
    }

    @Test func restoringAHistoryVersionUsesTheCurrentSHAAndReloadsOnSuccessOrStale() async throws {
        let list = fixtureText(try DecodingTests.fixture("doc-versions"))
        let version = fixtureText(try DecodingTests.fixture("doc-version"))
        let detail = fixtureText(try DecodingTests.fixture("doc-comments"))
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/example/versions":
                return .json(200, list)
            case "/app/v1/docs/example/version":
                return .json(200, version)
            case "/app/v1/docs/example/restore":
                if request.json?["sha"] as? String == "stale" {
                    return .json(409, #"{"error":{"code":"stale","message":"The document changed."}}"#)
                }
                return .json(200, #"{"said":"Restored.","path":"ledger.md","sha":"new"}"#)
            case "/app/v1/docs/example/doc":
                return .json(200, detail)
            default:
                return .json(200, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "example", cid: "conversation")
        let rows = try await store.versions(path: "ledger.md")
        let current = try #require(rows.first)
        let preview = try await store.version(path: "ledger.md", id: current.id)
        #expect(preview.version == current)
        #expect(server.requests[0].query("path") == "ledger.md")
        #expect(server.requests[1].query("id") == String(current.id))

        #expect(await store.restore(path: "ledger.md", id: 1, sha: "stale") == false)
        #expect(store.error?.message == "The document changed.")
        #expect(!store.loading)

        #expect(await store.restore(path: "ledger.md", id: 1, sha: current.sha))
        #expect(store.error == nil && !store.loading)
        #expect(store.said == "Restored.")
        let post = try #require(server.requests.last { $0.method == "POST" }?.json)
        #expect(post["id"] as? Int == 1)
        #expect(post["sha"] as? String == current.sha)
        #expect(post["cid"] as? String == "conversation")
        #expect(server.requests.filter { $0.path == "/app/v1/docs/example/doc" }.count == 2)
    }

    @Test func aPopoutNoticesWhenItsDocumentIsDeleted() async {
        let server = StubServer { _ in
            .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
        }
        let store = DocumentsStore(client: server.client, instance: "tundra")
        await store.followDocument("ledger.md")
        #expect(store.open?.path == "ledger.md")

        server.setAnswer { _ in
            .json(404, #"{"error": {"code": "not_found", "message": "Document deleted."}}"#)
        }
        await store.followDocument("ledger.md")
        #expect(store.open == nil)
        #expect(store.error?.code == "not_found")
    }

    @Test func aPopoutShowsAnInitialReadFailureAndKeepsItsTextThroughALaterFailure() async throws {
        let failure = StubServer.Response.json(500, #"{"error": {"code": "unavailable", "message": "Try again."}}"#)
        let server = StubServer { _ in failure }
        let store = DocumentsStore(client: server.client, instance: "tundra")
        await store.followDocument("ledger.md")
        #expect(store.open == nil)
        #expect(store.error?.status == 500)

        server.setAnswer { _ in
            .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
        }
        await store.followDocument("ledger.md")
        let detail = try #require(store.open)
        #expect(store.error == nil)

        server.setAnswer { _ in failure }
        await store.followDocument("ledger.md")
        #expect(store.open == detail)
        #expect(store.error == nil)
    }

    @Test func aSuccessfulFollowClearsTheFailureOnAnOpenDocument() async throws {
        let server = StubServer { _ in
            .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
        }
        let store = DocumentsStore(client: server.client, instance: "tundra")
        await store.load("ledger.md")
        let detail = try #require(store.open)

        server.setAnswer { _ in
            .json(500, #"{"error": {"code": "unavailable", "message": "Try again."}}"#)
        }
        await store.followDocument("ledger.md")
        #expect(store.open == detail)
        #expect(store.followFailure == "Try again.")
        #expect(store.error == nil)

        server.setAnswer { _ in
            .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
        }
        await store.followDocument("ledger.md")
        #expect(store.open == detail)
        #expect(store.followFailure == nil)
    }

    @Test func aPopoutDoesNotWriteThePanelsStore() async {
        let server = StubServer { request in
            let detail = fixtureText(try DecodingTests.fixture("doc-comments"))
            if request.query("path") == "other.md" {
                return .json(200, detail.replacingOccurrences(of: "ledger.md", with: "other.md"))
            }
            return .json(200, detail)
        }
        let panel = DocumentsStore(client: server.client, instance: "tundra")
        await panel.load("ledger.md")
        let popout = panel.sibling()
        await popout.followDocument("other.md")
        #expect(popout.open?.path == "other.md")
        #expect(panel.open?.path == "ledger.md")
    }

    @Test func aStaleSaveComesBackWithTheDiffAndSavingAgainWithItsShaReplacesIt() async throws {
        let server = StubServer { request in
            switch (request.path, request.json?["sha"] as? String) {
            case ("/app/v1/docs/tundra/save", "old"):
                return .json(409, #"{"error": {"code": "stale", "message": "It changed since you opened it.", "sha": "new", "diff": "-yours\n+theirs"}}"#)
            case ("/app/v1/docs/tundra/save", "new"):
                return .json(200, #"{"said": "saved · tundra gets the change with your next message", "path": "ledger.md", "sha": "newer"}"#)
            case ("/app/v1/docs/tundra/doc", _):
                return .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
            case ("/app/v1/docs/tundra", _):
                return .json(200, #"{"dir": "notes/docs", "max_bytes": 262144, "docs": []}"#)
            default:
                return .json(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "tundra", cid: "conversation")
        let stale = await store.save(path: "ledger.md", text: "mine", sha: "old")
        guard case .stale(let conflict) = stale else { Issue.record("not stale: \(stale)"); return }
        #expect(conflict.sha == "new")
        #expect(conflict.diff == "-yours\n+theirs")
        #expect(conflict.text == "mine")
        #expect(store.error == nil)                                      // a conflict is a choice, not an error

        let saved = await store.save(path: "ledger.md", text: conflict.text, sha: try #require(conflict.sha))
        guard case .saved(let answer) = saved else { Issue.record("not saved: \(saved)"); return }
        #expect(answer.sha == "newer")
        #expect(store.open?.path == "ledger.md")                         // read again after the save
        #expect(store.said?.hasPrefix("saved") == true)
        let saves = server.requests.filter { $0.path == "/app/v1/docs/tundra/save" }
        #expect(saves.count == 2 && saves.allSatisfy { $0.json?["cid"] as? String == "conversation" })
    }

    @Test func aCommentReadsTheDocumentAgainAndARefusalIsSaid() async throws {
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/tundra/doc":
                return .json(200, fixtureText(try DecodingTests.fixture("doc-comments")))
            case "/app/v1/docs/tundra/comment":
                return request.json?["text"] as? String == ""
                    ? .json(409, #"{"error": {"code": "refused", "message": "a comment needs text"}}"#)
                    : .json(200, #"{"said": "kept, not sent", "thread": "c4"}"#)
            default:
                return .json(200, #"{"dir": "notes/docs", "max_bytes": 262144, "docs": []}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "tundra")
        await store.load("ledger.md")
        let doc = try #require(store.open)
        #expect(await store.comment(anchor: nil, text: "Whole thing?", send: .keep))
        let posted = try #require(server.requests.first { $0.path == "/app/v1/docs/tundra/comment" }?.json)
        #expect(posted["sha"] as? String == doc.sha)
        #expect(posted["send"] as? String == "")
        #expect(posted.keys.contains("anchor") && posted["anchor"] is NSNull)
        #expect(server.requests.filter { $0.path == "/app/v1/docs/tundra/doc" }.count == 2)
        #expect(await store.comment(anchor: nil, text: "", send: .now) == false)
        #expect(store.error?.message == "a comment needs text")
    }

    /// Bug: Download on a too-big document cleared `error`, which that page is drawn from, and left a spinner.
    @Test func aDownloadLeavesTheTooBigPageAsItWas() async throws {
        let bytes = Data("# Big\n\nè\n".utf8)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/docs/tundra/doc":
                return .json(409, #"{"error": {"code": "too_big", "message": "Over 256 KB: download it."}}"#)
            case "/app/v1/docs/tundra/raw":
                return .data(bytes)
            default:
                return .json(200, #"{"dir": "notes/docs", "max_bytes": 262144, "docs": []}"#)
            }
        }
        let store = DocumentsStore(client: server.client, instance: "tundra")
        await store.load("q4/big.md")
        #expect(store.error?.code == "too_big")
        let file = try await store.download("q4/big.md")
        #expect(file.data == bytes)
        #expect(server.requests.last?.query("path") == "q4/big.md")
        #expect(store.error?.code == "too_big")                          // still the page's reason, not a spinner
    }
}

@MainActor
struct ChatStoreUITests {
    func makeStore(_ server: StubServer, folder: URL) throws -> InstancesStore {
        InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "outbox")),
                       drafts: DraftStore(directory: folder.appending(path: "drafts")))
    }

    @Test func aDocumentReplyUsesTheOpenThreadOrOpensItsInstancesMain() throws {
        let folder = try temporaryFolder("document-reply")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, "{}") }
        let store = try makeStore(server, folder: folder)
        let open = store.chat("example", .thread("thread"))
        let other = store.chat("other", .thread("other-thread"))
        let archived = store.chat("example", .earlier("ended"))
        let main = store.chat("example", .from)

        #expect(store.addDocumentQuote(" text ", path: "ledger.md", instance: "example", visible: open) == open.ref)
        #expect(open.draft.quotes.map(\.quote) == ["text"])
        #expect(open.draft.quotes.map(\.doc) == ["ledger.md"])
        #expect(store.addDocumentQuote("second", path: "ledger.md", instance: "example", visible: other) == .from)
        #expect(store.addDocumentQuote("third", path: "ledger.md", instance: "example", visible: nil) == .from)
        #expect(store.addDocumentQuote("fourth", path: "ledger.md", instance: "example", visible: archived) == .from)
        #expect(main.draft.quotes.map(\.quote) == ["second", "third", "fourth"])
        #expect(other.draft.quotes.isEmpty && archived.draft.quotes.isEmpty)
    }

    @Test func ratingsPostWhatTheContractAsks() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, #"{"said": "Feedback kept.", "id": "f-1"}"#) }
        let store = try makeStore(server, folder: folder)
        let chat = store.archivedChat("tundra", cid: "web-3f9a1c0d7e2b4a65")
        #expect(await chat.rate(k: 3, thumb: "down", reason: "wrong month") == "f-1")
        #expect(await chat.rate(file: "m.md", thumb: "up") == "f-1")
        await chat.unpend("f-1")
        await chat.sendRating("f-1", reason: "better")
        let bodies = server.requests.compactMap(\.json)
        #expect(bodies[0]["kind"] as? String == "chat")
        #expect(bodies[0]["cid"] as? String == "web-3f9a1c0d7e2b4a65")
        #expect(bodies[0]["k"] as? Int == 3)
        #expect(bodies[1]["kind"] as? String == "message")
        #expect(bodies[1]["file"] as? String == "m.md")
        #expect(bodies[2]["op"] as? String == "unpend")
        #expect(bodies[3]["reason"] as? String == "better")
        #expect(chat.said == "Feedback kept.")
        #expect(server.requests.allSatisfy { $0.path == "/app/v1/feedback/tundra" })
    }

    /// Issue #486: `ChatStore.rate` forwards `about` when set and omits it for ordinary ratings.
    @Test func deliveryRatingsSendAboutForChatAndMessageAndOmitItOtherwise() async throws {
        let folder = try temporaryFolder("ui-delivery-rating")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, #"{"said": "Feedback kept.", "id": "f-1"}"#) }
        let store = try makeStore(server, folder: folder)
        let chat = store.archivedChat("tundra", cid: "web-3f9a1c0d7e2b4a65")
        #expect(await chat.rate(k: 3, thumb: "down", reason: "Notification not needed", about: "delivery") == "f-1")
        #expect(await chat.rate(file: "m.md", thumb: "down", reason: "Notification not needed", about: "delivery") == "f-1")
        #expect(await chat.rate(k: 3, thumb: "down", reason: "wrong month") == "f-1")
        let bodies = server.requests.compactMap(\.json)
        #expect(bodies.count == 3)
        #expect(bodies[0]["kind"] as? String == "chat")
        #expect(bodies[0]["cid"] as? String == "web-3f9a1c0d7e2b4a65")
        #expect(bodies[0]["k"] as? Int == 3)
        #expect(bodies[0]["reason"] as? String == "Notification not needed")
        #expect(bodies[0]["about"] as? String == "delivery")
        #expect(bodies[1]["kind"] as? String == "message")
        #expect(bodies[1]["file"] as? String == "m.md")
        #expect(bodies[1]["reason"] as? String == "Notification not needed")
        #expect(bodies[1]["about"] as? String == "delivery")
        #expect(bodies[2]["about"] == nil)
    }

    @Test func aNotSentMessageGoesBackToTheComposerWithItsFilesAndLeavesTheOutbox() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            throw StubServer.NetworkDown()
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        #expect(chat.attach(data: Data("x".utf8), name: "note.txt"))
        chat.draft.text = "Rerun it"
        chat.addQuote("Ship it?")
        _ = await chat.send()
        let lost = try #require(chat.unsent.first)
        chat.draft.text = "also"
        chat.editUnsent(lost.mid)
        #expect(chat.unsent.isEmpty)
        #expect(chat.draft.text == "also\n\nRerun it")
        #expect(chat.draft.quotes == [Quote(quote: "Ship it?")])
        let file = try #require(chat.draft.attachments.first)
        #expect(try Data(contentsOf: try #require(chat.fileURL(of: file))) == Data("x".utf8))
        chat.removeAttachment(file.id)
        chat.removeQuote(at: 0)
        #expect(try store.drafts.load("tundra", cid: "from") == Draft(text: "also\n\nRerun it"))
    }

    /// Bug: offline said the same thing three times: the not-sent row, the offline banner and a red status line.
    @Test func aSendThatFailsIsSaidByItsRowNotAgainByTheStatusLine() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            throw StubServer.NetworkDown()
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        chat.draft.text = "Rerun it"
        _ = await chat.send()
        #expect(chat.unsent.first?.reason?.isEmpty == false)
        #expect(chat.actionError == nil)
    }

    /// Bug: a 'sent to <instance>' toast repeated what the timeline already shows.
    @Test func aSuccessfulSendClearsTheStatusToast() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            return request.path.hasSuffix("/send") ? .json(200, #"{"said":"sent to tundra","chat":"web-1","file":null}"#)
                : .json(200, #"{"said":"Feedback kept.","id":"f-1"}"#)
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        await chat.unpend("f-1")                    // an earlier action's answer, which the send must not leave up
        #expect(chat.said == "Feedback kept.")
        chat.draft.text = "Rerun it"
        let answer = try await chat.send().get()
        #expect(answer.said == "sent to tundra")
        #expect(chat.said == nil)
    }

    /// Bug: queued showed its wording twice: the toast and the row.
    @Test func aQueuedMessageLeavesTheSayingToItsRow() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            return request.path.hasSuffix("/send") ? .json(200, #"{"said": "queued — sent when this reply ends", "chat": "web-1", "file": null}"#)
                : .json(200, "{}")
        }
        let store = try makeStore(server, folder: folder)
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        chat.draft.text = "After that"
        _ = await chat.send(mode: .queue)
        #expect(chat.said == nil)
        chat.draft.text = "Now"
        _ = await chat.send(mode: .now)
        #expect(chat.said == nil)
    }

    @Test func coveringTheChatAsksAgainAtOnceWithWatch0() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let idle = fixtureText(try DecodingTests.fixture("idle"))
        let server = StubServer { request in
            // The first answers at once; a long-poll is held (here: answered 304 after a moment).
            if request.query("since") != nil { Thread.sleep(forTimeInterval: 0.2); return .notModified }
            return .json(200, idle)
        }
        let store = try makeStore(server, folder: folder)
        let chat = store.chat("tundra")
        chat.start()
        try await waitUntil { chat.feed != nil }
        chat.setWatching(false)
        try await waitUntil { server.requests.contains { $0.query("watch") == "0" } }
        #expect(chat.isPolling)
        chat.stop()
        #expect(!chat.isPolling)
    }
}

struct NotificationPolicyTests {
    @Test func theChatOnScreenGetsNoBanner() {
        #expect(AppModel.presentation(for: "tundra", visibleChat: ChatTarget(instance: "tundra")) == [.badge])
        #expect(AppModel.presentation(for: "tundra", visibleChat: ChatTarget(instance: "wisp")).contains(.banner))
        #expect(AppModel.presentation(for: "tundra", visibleChat: nil).contains(.banner))
        #expect(AppModel.presentation(for: nil, visibleChat: ChatTarget(instance: "tundra")).contains(.banner))
    }

    /// A reply in another thread, or an untargeted Main notification, banners while a thread is on screen.
    @Test func anotherThreadOfTheInstanceOnScreenStillGetsABanner() {
        let onA = ChatTarget(instance: "tundra", cid: "web-a")
        #expect(AppModel.presentation(for: "tundra", cid: "web-a", visibleChat: onA) == [.badge])
        #expect(AppModel.presentation(for: "tundra", cid: "web-b", visibleChat: onA).contains(.banner))
        #expect(AppModel.presentation(for: "tundra", cid: "from", visibleChat: onA).contains(.banner))
        #expect(AppModel.presentation(for: "tundra", cid: nil, visibleChat: onA).contains(.banner))
        #expect(AppModel.presentation(for: "tundra", cid: "from",
                                      visibleChat: ChatTarget(instance: "tundra", cid: "from")) == [.badge])
        // Two chats side by side on the Mac: each shows its own reply, a third still says so.
        let both = [onA, ChatTarget(instance: "tundra", cid: "from")]
        #expect(AppModel.presentation(for: "tundra", cid: "web-a", visibleChats: both) == [.badge])
        #expect(AppModel.presentation(for: "tundra", visibleChats: both) == [.badge])
        #expect(AppModel.presentation(for: "tundra", cid: "web-b", visibleChats: both).contains(.banner))
    }
}

@MainActor
func waitUntil(timeout: Duration = .seconds(60), _ condition: @MainActor () -> Bool) async throws {
    let clock = ContinuousClock()
    let deadline = clock.now + timeout
    while !condition() {
        if clock.now > deadline { throw CancellationError() }
        try await Task.sleep(for: .milliseconds(20))
    }
}

struct AppLinksTests {
    @Test func aChatLinkNamesItsInstanceAndNothingElseDoes() throws {
        #expect(AppLinks.instance(in: try #require(AppLinks.chat("tundra"))) == "tundra")
        #expect(AppLinks.instance(in: URL(string: "shaft://chat/wisp-2")!) == "wisp-2")
        #expect(AppLinks.instance(in: URL(string: "shaft://chat/")!) == nil)
        #expect(AppLinks.instance(in: URL(string: "shaft://chat/../etc")!) == nil)
        #expect(AppLinks.instance(in: URL(string: "https://chat/tundra")!) == nil)
        #expect(AppLinks.instance(in: URL(string: "shaft://docs/tundra")!) == nil)
    }

    @Test func aThreadLinkNamesItsThread() throws {
        let link = try #require(AppLinks.chat("tundra", cid: "web-3f9a1c0d7e2b4a65"))
        #expect(link.absoluteString == "shaft://chat/tundra/web-3f9a1c0d7e2b4a65")
        #expect(AppLinks.target(in: link) == ChatTarget(instance: "tundra", cid: "web-3f9a1c0d7e2b4a65"))
        #expect(AppLinks.target(in: link)?.ref == .thread("web-3f9a1c0d7e2b4a65"))
        #expect(AppLinks.target(in: URL(string: "shaft://chat/tundra/from")!)?.ref == .from)
        #expect(AppLinks.target(in: URL(string: "shaft://chat/tundra")!) == ChatTarget(instance: "tundra"))
        #expect(AppLinks.target(in: URL(string: "shaft://chat/tundra")!)?.ref == .from)
        #expect(AppLinks.target(in: URL(string: "shaft://chat/tundra/..")!) == nil)
    }
}

@MainActor
struct ReconnectTests {
    @Test func aSendThatGetsThroughEndsTheOfflineWaitAtOnce() async throws {
        let folder = try temporaryFolder("ui")
        defer { try? FileManager.default.removeItem(at: folder) }
        let idle = fixtureText(try DecodingTests.fixture("idle"))
        let server = StubServer { request in
            if request.path.hasPrefix("/app/v1/threads/") { return .json(200, ThreadsTests.threadsJSON) }
            throw StubServer.NetworkDown()
        }
        let store = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        await store.refreshThreads("tundra")
        let chat = store.chat("tundra", .from)
        chat.start()
        defer { chat.stop() }
        // Long enough into the backoff that the next try is seconds away.
        try await waitUntil(timeout: .seconds(20)) {
            if case .retrying(_, let at) = chat.connection { at.timeIntervalSinceNow > 2.5 } else { false }
        }
        guard case .retrying(_, let retryAt) = chat.connection else {
            Issue.record("expected a pending retry")
            return
        }
        // The server is back: the send gets through, and the feed is asked for now, not after the backoff.
        server.setAnswer { request in
            request.path.hasSuffix("/send") ? .json(200, #"{"said": "sent to tundra", "chat": "web-1", "file": null}"#)
                                            : .json(200, idle)
        }
        chat.draft.text = "back online"
        _ = await chat.send()
        try #require(await eventually { chat.connection == .live })
        #expect(Date() < retryAt)
    }
}

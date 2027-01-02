import Foundation
import Testing
@testable import SHAFTKit

struct WidgetPageTests {
    private static let artifact = WidgetPageRef(id: "wisp/checklist")!
    private static let document = WidgetPageRef(id: "tundra/doc:Lists/Week plan.md")!
    private static let route = "/app/v1/widget/wisp"
    private static let gone = StubServer.Response.json(404, #"{"error":{"code":"gone","message":"Page is gone."}}"#)
    private static let page = WidgetPage(kind: .artifact, title: "Checklist", text: "", items: ["Milk"],
                                         open: 1, done: 2, updated: nil, problem: "")

    private struct Fixture {
        let file = FileManager.default.temporaryDirectory.appending(path: "widget-\(UUID()).json")
        let server: StubServer
        let store: MemoryCredentialStore
        var loader: WidgetLoader { WidgetLoader(store: store, file: file, session: server.session) }

        init(_ answer: @escaping @Sendable (StubServer.Request) throws -> StubServer.Response = { _ in
            WidgetPageTests.response()
        }) {
            server = StubServer(answer: answer)
            store = MemoryCredentialStore(server.credential)
        }

        func cleanUp() { try? FileManager.default.removeItem(at: file) }
    }

    private static func response(title: String = "Checklist") -> StubServer.Response {
        .json(200, #"{"kind":"artifact","title":"\#(title)","text":"","items":["Milk"],"open":1,"done":2,"updated":null,"problem":""}"#)
    }

    @Test func refsMatchPinsAndLinksRoundTrip() throws {
        #expect(Self.artifact.target == .artifact(slug: "checklist"))
        #expect(Self.artifact.pin.title == "checklist")
        #expect(Self.document.target == .document(path: "Lists/Week plan.md"))
        #expect(Self.document.pin.title == "Week plan.md")
        for ref in [Self.artifact, Self.document] {
            #expect(ref.pin.id == ref.id)
            #expect(WidgetPageRef(ref.pin) == ref)
            let data = try JSONEncoder().encode(ref)
            #expect(try JSONDecoder().decode(WidgetPageRef.self, from: data) == ref)
            let url = try #require(AppLinks.link(to: ref))
            #expect(AppLinks.destination(in: url) == .page(ref.pin))
        }
        let encoded = try #require(URL(string: "shaft://page/tundra?path=Lists%2FWeek%20plan.md"))
        #expect(AppLinks.destination(in: encoded) == .page(Self.document.pin))
    }

    @Test func goneAndUnpairedPagesHaveNoLink() {
        let now = Date.now
        let linked: [WidgetPageContent] = [
            .page(Self.page, fetchedAt: now, failure: nil),
            .page(Self.page, fetchedAt: now, failure: .notReachable),
            .unavailable(.couldNotRead),
            .notChosen,
        ]
        for content in linked {
            #expect(content.link(for: Self.artifact) == AppLinks.link(to: Self.artifact))
            #expect(content.link(for: nil) == nil)
        }
        #expect(WidgetPageContent.gone.link(for: Self.artifact) == nil)
        #expect(WidgetPageContent.notPaired.link(for: Self.artifact) == nil)
    }

    @Test(arguments: ["", "wisp", "/checklist", "wisp/", "Wisp/checklist", "_wisp/checklist", "wisp/-item",
                      "wisp/Checklist", "wisp/one/two", "wisp/doc:", "wisp/doc:/a.md",
                      "wisp/doc:../a.md", "wisp/doc:Lists/../a.md", "wisp/doc:Lists//a.md"])
    func malformedRefsAreRejected(_ id: String) {
        #expect(WidgetPageRef(id: id) == nil)
    }

    @Test(arguments: [
        "https://page/wisp?slug=checklist", "shaft://page/Wisp?slug=checklist", "shaft://page/1wisp?slug=checklist",
        "shaft://page/wisp/?slug=checklist", "shaft://page//wisp?slug=checklist", "shaft://page/wisp/other?slug=checklist",
        "shaft://page/%2Fwisp?slug=checklist", "shaft://page/wisp", "shaft://page/wisp?slug",
        "shaft://page/wisp?path=", "shaft://page/wisp?slug=checklist&slug=other",
        "shaft://page/wisp?path=a.md&slug=other", "shaft://page/wisp?slug=checklist&other=1",
        "shaft://page/wisp?slug=%2e%2e", "shaft://page/wisp?slug=doc%3Afile.md",
        "shaft://page/wisp?path=%2Fa.md", "shaft://page/wisp?path=foo%2F%2E%2E%2Fa.md",
        "shaft://page/wisp?path=foo%5C..%5Ca.md", "shaft://page/wisp?path=%252e%252e%252fa.md",
        "shaft://page/wisp?path=foo%00.md", "shaft://page/wisp?path=C%3A%2Fa.md",
        "shaft://user@page/wisp?slug=checklist", "shaft://page:9000/wisp?slug=checklist", "shaft://page/wisp?slug=checklist#x"
    ])
    func hostileLinksAreRejected(_ address: String) throws {
        #expect(AppLinks.destination(in: try #require(URL(string: address))) == nil)
    }

    @Test func documentRouteDecodesNullCountsAndAStamp() async throws {
        let f = Fixture { _ in
            .json(200, #"""
            {"kind":"document","title":"Week plan","text":"Check the list.","items":[],"open":null,"done":null,
             "updated":"2026-11-30T10:00:00Z","problem":""}
            """#)
        }
        defer { f.cleanUp() }
        let page = try await f.server.client.widgetPage(Self.document)
        #expect(page.kind == .document && page.open == nil && page.done == nil)
        #expect(page.updated == SHAFTJSON.parseStamp("2026-11-30T10:00:00Z"))
        let request = try #require(f.server.requests.first)
        #expect(request.method == "GET" && request.path == "/app/v1/widget/tundra")
        #expect(request.query("path") == "Lists/Week plan.md" && request.query("slug") == nil)
    }

    @Test func freshAndGone() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let now = Date.now
        #expect(await f.loader.loadPage(Self.artifact, now: now) == .page(Self.page, fetchedAt: now, failure: nil))
        #expect(f.loader.keptPage(Self.artifact) == Self.page)
        let request = try #require(f.server.requests.first)
        #expect(request.path == Self.route && request.query("slug") == "checklist" && request.query("path") == nil)
        f.server.setAnswer { _ in Self.gone }
        #expect(await f.loader.loadPage(Self.artifact) == .gone)
        #expect(f.loader.keptPage(Self.artifact) == nil)
        f.server.setAnswer { _ in throw StubServer.NetworkDown() }
        #expect(await f.loader.loadPage(Self.artifact) == .gone)
    }

    @Test func tickPostsTheShownItemAndKeepsTheReturnedPage() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = await f.loader.loadPage(Self.artifact)
        f.server.setAnswer { _ in
            .json(200, #"""
            {"kind":"artifact","title":"Checklist","text":"","items":["Bread"],"done_items":["Milk"],
             "open":1,"done":1,"problem":"","tickable":["Bread"],"rev":"new-rev"}
            """#)
        }

        try await f.loader.tickItem(Self.artifact, text: "Milk", rev: "old-rev")

        #expect(f.server.requests.map(\.method) == ["GET", "POST"])
        let request = try #require(f.server.requests.last)
        #expect(request.path == Self.route + "/tick")
        #expect(request.url.query == nil)
        #expect(request.header("Authorization") == f.server.credential.bearer)
        #expect(request.json as? [String: String] == ["slug": "checklist", "text": "Milk", "rev": "old-rev"])
        var expected = WidgetPage(kind: .artifact, title: "Checklist", text: "", items: ["Bread"],
                                  doneItems: ["Milk"], open: 1, done: 1, updated: nil, problem: "")
        expected.tickable = ["Bread"]
        expected.rev = "new-rev"
        #expect(f.loader.keptPage(Self.artifact) == expected)
    }

    @Test(arguments: ["changed", "not_ticked", "not_drawn"])
    func refusedTickKeepsThePageAndSaysSo(code: String) async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = await f.loader.loadPage(Self.artifact)
        let before = f.loader.keptPage(Self.artifact)
        let status = code == "not_drawn" ? 503 : 409
        f.server.setAnswer { _ in .json(status, #"{"error":{"code":"\#(code)","message":"Tick failed."}}"#) }

        let error = await #expect(throws: APIError.self) {
            try await f.loader.tickItem(Self.artifact, text: "Milk", rev: "old-rev")
        }
        #expect(error?.status == status)
        #expect(error?.code == code)
        #expect(f.loader.keptPage(Self.artifact) == before)

        f.server.setAnswer { _ in Self.response() }
        func says(at now: Date) async -> Bool? {
            guard case .page(let page, _, failure: nil) = await f.loader.loadPage(Self.artifact, now: now) else { return nil }
            return page.tickFailed
        }
        #expect(await says(at: .now) == true)
        #expect(await says(at: .now.addingTimeInterval(120)) == false)
        f.server.setAnswer { _ in
            .json(200, #"{"kind":"artifact","title":"Done","text":"","items":["Bread"],"done_items":["Milk"],"open":1,"done":1,"updated":null,"problem":""}"#)
        }
        #expect(await says(at: .now) == false)          // it was kept after all
    }

    @Test func unreachableTickKeepsThePage() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = await f.loader.loadPage(Self.artifact)
        let before = f.loader.keptPage(Self.artifact)
        f.server.setAnswer { _ in throw StubServer.NetworkDown() }

        await #expect(throws: APIError.self) {
            try await f.loader.tickItem(Self.artifact, text: "Milk", rev: "old-rev")
        }
        #expect(f.loader.keptPage(Self.artifact) == before)
    }

    @Test func aTickAnswerDoesNotCoverAPageAskedForLater() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let asked = Date.now
        _ = await f.loader.loadPage(Self.artifact, now: asked.addingTimeInterval(5))
        let newer = f.loader.keptPage(Self.artifact)
        f.server.setAnswer { _ in
            .json(200, #"{"kind":"artifact","title":"Older","text":"","items":[],"open":0,"done":1,"updated":null,"problem":""}"#)
        }
        try await f.loader.tickItem(Self.artifact, text: "Milk", rev: "old-rev", now: asked)
        #expect(f.loader.keptPage(Self.artifact) == newer)
    }

    @Test func lostTickReplyDoesNotResendEvenIfPairingChanges() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let other = StubServer { _ in Self.response() }
        let replacement = other.credential
        let store = f.store
        _ = await f.loader.loadPage(Self.artifact)
        let before = try Data(contentsOf: f.file)
        f.server.setAnswer { _ in
            try store.save(replacement)
            throw URLError(.networkConnectionLost)
        }

        await #expect(throws: APIError.self) {
            try await f.loader.tickItem(Self.artifact, text: "Milk", rev: "old-rev")
        }
        #expect(f.server.requests.map(\.method) == ["GET", "POST"])
        #expect(other.requests.isEmpty)
        #expect(try Data(contentsOf: f.file) == before)
    }

    @Test func onlyFreshUniqueOpenArtifactItemsCanBeTicked() {
        var page = Self.page
        let now = Date.now
        func canTick(_ text: String = "Milk", ref: WidgetPageRef? = Self.artifact, failure: WidgetPageFailure? = nil) -> Bool {
            WidgetPageContent.page(page, fetchedAt: now, failure: failure).canTick(text, for: ref)
        }

        page.rev = "old-rev"
        #expect(!canTick())
        page.tickable = ["Milk"]
        page.rev = ""
        #expect(!canTick())
        page.rev = "old-rev"
        page.doneItems = ["Bread"]
        #expect(canTick())
        #expect(!canTick("Bread"))
        #expect(!canTick(ref: Self.document))
        #expect(!canTick(ref: nil))
        #expect(!canTick(failure: .notReachable))
        #expect(!WidgetPageContent.gone.canTick("Milk", for: Self.artifact))
        page.items.append("Bread")
        #expect(!canTick("Bread"))
        page.items.append("Milk")
        #expect(!canTick())
    }

    @Test func serverFailuresShowTheReasonWithOrWithoutAKeptPage() async {
        let f = Fixture()
        defer { f.cleanUp() }
        let now = Date.now
        _ = await f.loader.loadPage(Self.artifact, now: now)
        let cases: [(StubServer.Response, WidgetPageFailure)] = [
            (.json(404, #"{"error":{"code":"not_found","message":"Unknown route."}}"#), .outdatedServer),
            (.json(404, "<html>Not found</html>"), .outdatedServer),
            (.json(409, #"{"error":{"code":"refused","message":"Cannot read the document."}}"#), .couldNotRead),
            (.json(500, "{}"), .couldNotRead),
            (.json(403, "Forbidden"), .couldNotRead),
            (.json(200, "{}"), .couldNotRead),
        ]
        for (response, reason) in cases {
            f.server.setAnswer { _ in response }
            #expect(await f.loader.loadPage(Self.artifact) == .page(Self.page, fetchedAt: now, failure: reason))
            #expect(await f.loader.loadPage(Self.document) == .unavailable(reason))
        }
    }

    @Test(arguments: [URLError.Code.notConnectedToInternet, .cancelled])
    func transportFailureShowsNotReachableWithOrWithoutAKeptPage(code: URLError.Code) async {
        let f = Fixture()
        defer { f.cleanUp() }
        let now = Date.now
        _ = await f.loader.loadPage(Self.artifact, now: now)
        f.server.setAnswer { _ in throw URLError(code) }
        #expect(await f.loader.loadPage(Self.artifact) == .page(Self.page, fetchedAt: now, failure: .notReachable))
        #expect(await f.loader.loadPage(Self.document) == .unavailable(.notReachable))
    }

    @Test func oldServerJSONDecodesWithDefaults() async throws {
        let f = Fixture { _ in
            .json(200, #"{"kind":"artifact","title":"Shopping","text":"","items":["Milk"],"open":1,"done":2,"updated":null,"problem":""}"#)
        }
        defer { f.cleanUp() }
        let page = try await f.server.client.widgetPage(Self.artifact)
        #expect(page.title == "Shopping")
        #expect(page.items == ["Milk"])
        #expect(page.doneItems == [])
        #expect(page.reason == "")
        #expect(page.tickable.isEmpty)
        #expect(page.rev == "")
    }

    @Test func newServerJSONDecodesAndRoundTripsOnDisk() async throws {
        let f = Fixture { _ in
            .json(200, #"""
            {"kind":"artifact","title":"Shopping","text":"","items":["Milk"],
             "done_items":["Bread"],"open":1,"done":1,"updated":null,"problem":"","reason":"",
             "tickable":["Milk"],"rev":"old-rev"}
            """#)
        }
        defer { f.cleanUp() }
        let now = Date.now
        var expected = WidgetPage(kind: .artifact, title: "Shopping", text: "", items: ["Milk"],
                                  doneItems: ["Bread"], open: 1, done: 1, updated: nil, problem: "", reason: "")
        expected.tickable = ["Milk"]
        expected.rev = "old-rev"
        #expect(await f.loader.loadPage(Self.artifact, now: now) == .page(expected, fetchedAt: now, failure: nil))
        #expect(f.loader.keptPage(Self.artifact) == expected)

        for (offset, reason) in ["empty", "no_browser", "no_summary"].enumerated() {
            f.server.setAnswer { _ in
                .json(200, #"""
                {"kind":"artifact","title":"Shopping","text":"","items":[],"done_items":[],
                 "open":null,"done":null,"updated":null,"problem":"","reason":"\#(reason)"}
                """#)
            }
            let later = now.addingTimeInterval(Double(offset + 1))
            let emptyPage = WidgetPage(kind: .artifact, title: "Shopping", text: "", items: [],
                                       doneItems: [], open: nil, done: nil, updated: nil, problem: "", reason: reason)
            #expect(await f.loader.loadPage(Self.artifact, now: later) == .page(emptyPage, fetchedAt: later, failure: nil))
            #expect(f.loader.keptPage(Self.artifact) == emptyPage)
        }
    }

    @Test func unknownReasonIsToleratedAndKept() async throws {
        let f = Fixture { _ in
            .json(200, #"""
            {"kind":"artifact","title":"Shopping","text":"","items":[],"done_items":[],
             "open":null,"done":null,"updated":null,"problem":"","reason":"future_reason"}
            """#)
        }
        defer { f.cleanUp() }
        let now = Date.now
        let expected = WidgetPage(kind: .artifact, title: "Shopping", text: "", items: [],
                                  doneItems: [], open: nil, done: nil, updated: nil, problem: "", reason: "future_reason")
        #expect(await f.loader.loadPage(Self.artifact, now: now) == .page(expected, fetchedAt: now, failure: nil))
        #expect(f.loader.keptPage(Self.artifact) == expected)
    }

    @Test func oldKeptFileWithoutNewFieldsStillShowsItsPage() async throws {
        let f = Fixture { _ in throw StubServer.NetworkDown() }
        defer { f.cleanUp() }
        let credential = f.server.credential
        let fetchedAt = Date(timeIntervalSinceReferenceDate: Date.now.timeIntervalSinceReferenceDate.rounded(.towardZero))
        let bytes = Data(#"""
        {"pairing":"\#(credential.baseURL.absoluteString) \#(credential.device)",
         "pages":{"wisp/checklist":{"page":{"kind":"artifact","title":"Shopping","text":"","items":["Milk"],
                                            "open":1,"done":2,"problem":""},
                                    "fetchedAt":\#(fetchedAt.timeIntervalSinceReferenceDate)}}}
        """#.utf8)
        try bytes.write(to: f.file)
        let expected = WidgetPage(kind: .artifact, title: "Shopping", text: "", items: ["Milk"],
                                  doneItems: [], open: 1, done: 2, updated: nil, problem: "", reason: "")
        #expect(f.loader.keptPage(Self.artifact) == expected)
        #expect(await f.loader.loadPage(Self.artifact, now: fetchedAt.addingTimeInterval(60))
                == .page(expected, fetchedAt: fetchedAt, failure: .notReachable))
    }

    @Test func oldKeptFileDecodesAndKeepsItsSnapshotWhenAPageIsAdded() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let credential = f.server.credential
        let bytes = Data(#"""
        {"pairing":"\#(credential.baseURL.absoluteString) \#(credential.device)",
         "snapshot":{"fetchedAt":0,"waiting":[],"instances":[]},"asOf":0}
        """#.utf8)
        try bytes.write(to: f.file)
        let snapshot = try #require(f.loader.keptSnapshot())
        #expect(f.loader.keptPage(Self.artifact) == nil)
        _ = await f.loader.loadPage(Self.artifact)
        #expect(f.loader.keptSnapshot() == snapshot)
        #expect(f.loader.keptPage(Self.artifact) == Self.page)
    }

    @Test func pagesExpireThirtyDaysAfterFetch() async {
        let f = Fixture()
        defer { f.cleanUp() }
        let now = Date.now
        let expiry = now.addingTimeInterval(30 * 24 * 60 * 60)
        _ = await f.loader.loadPage(Self.artifact, now: now)
        f.server.setAnswer { _ in throw StubServer.NetworkDown() }
        #expect(await f.loader.loadPage(Self.artifact, now: expiry.addingTimeInterval(-1))
                == .page(Self.page, fetchedAt: now, failure: .notReachable))
        #expect(await f.loader.loadPage(Self.artifact, now: expiry) == .unavailable(.notReachable))
        #expect(f.loader.keptPage(Self.artifact) == nil)
    }

    @Test(arguments: [true, false])
    func serverOrLocalUnpairingForgetsTheFile(serverUnpaired: Bool) async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = await f.loader.loadPage(Self.artifact)
        #expect(FileManager.default.fileExists(atPath: f.file.path))
        if serverUnpaired {
            f.server.setAnswer { _ in .json(401, #"{"error":{"code":"unpaired","message":"Pair again."}}"#) }
        } else {
            try f.store.delete()
        }
        #expect(await f.loader.loadPage(Self.artifact) == .notPaired)
        #expect(!FileManager.default.fileExists(atPath: f.file.path))
    }

    @Test(arguments: [true, false])
    func aLateAnswerCannotReplaceANewerAnswer(newerGone: Bool) async {
        let f = Fixture()
        defer { f.cleanUp() }
        let started = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { started.continuation.finish(); release.continuation.finish() }
        var held = newerGone ? Self.response() : Self.gone
        held.beforeReply = {
            started.continuation.yield(())
            for await _ in release.stream { break }
        }
        let old = held
        f.server.setAnswer { _ in old }
        let now = Date.now
        let then = now.addingTimeInterval(1)
        let earlier = Task { await f.loader.loadPage(Self.artifact, now: now) }
        for await _ in started.stream { break }
        f.server.setAnswer { _ in newerGone ? Self.gone : Self.response() }
        let expected: WidgetPageContent = newerGone ? .gone : .page(Self.page, fetchedAt: then, failure: nil)
        #expect(await f.loader.loadPage(Self.artifact, now: then) == expected)
        release.continuation.finish()
        #expect(await earlier.value == expected)
        #expect(f.loader.keptPage(Self.artifact) == (newerGone ? nil : Self.page))
    }

    @Test(arguments: [true, false])
    func pairingChangesWhileAnAnswerIsOnItsWay(unpaired: Bool) async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = await f.loader.loadPage(Self.artifact)
        let started = AsyncStream<Void>.makeStream()
        let release = AsyncStream<Void>.makeStream()
        defer { started.continuation.finish(); release.continuation.finish() }
        var held = Self.response(title: "Old")
        held.beforeReply = {
            started.continuation.yield(())
            for await _ in release.stream { break }
        }
        let old = held
        f.server.setAnswer { _ in old }
        let inFlight = Task { await f.loader.loadPage(Self.artifact) }
        for await _ in started.stream { break }
        if unpaired {
            try f.store.delete()
            #expect(f.loader.keptPage(Self.artifact) == nil)
            release.continuation.finish()
            #expect(await inFlight.value == .notPaired)
            #expect(f.loader.keptPage(Self.artifact) == nil)
        } else {
            var credential = f.server.credential
            credential.device = "0123456789abcdef"
            try f.store.save(credential)
            let bearer = credential.bearer
            f.server.setAnswer { request in
                guard request.header("Authorization") == bearer else { throw StubServer.NetworkDown() }
                return Self.response(title: "New")
            }
            #expect(f.loader.keptPage(Self.artifact) == nil)
            release.continuation.finish()
            guard case .page(let page, _, failure: nil) = await inFlight.value else {
                Issue.record("Expected a fresh page from the new pairing")
                return
            }
            #expect(page.title == "New")
            #expect(f.loader.keptPage(Self.artifact) == page)
        }
    }

    @MainActor
    @Test func pageDestinationCanBeConsumedAndOpenedAgain() {
        let model = AppModel(start: { throw StubServer.NetworkDown() })
        model.open(.page(Self.artifact.pin))
        #expect(model.openPage == Self.artifact.pin)
        model.openPage = nil
        model.open(.page(Self.artifact.pin))
        #expect(model.openPage == Self.artifact.pin)
    }
}

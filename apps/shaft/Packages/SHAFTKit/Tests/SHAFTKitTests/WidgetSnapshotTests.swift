import Foundation
import Testing
@testable import SHAFTKit

struct WidgetSnapshotTests {
    private static let now = SHAFTJSON.parseStamp("2026-11-30T10:00:00Z")!
    private static let firing = "2026-11-30T09:59:00Z"
    private static let reminderID = "r-20261130-0123abcd"
    private static let pushPath = "/app/v1/push/widgets"
    private static let remindersPath = "/app/v1/reminders"
    private static let completePath = "\(remindersPath)/\(reminderID)/complete"
    private static let instanceJSON = ["wisp", "tundra"].map { name in
        #"{"name":"\#(name)","state":"idle","since":"","model":"","usd_today":0,"line":"","replying":false,"unread":false,"next_cycle":"","voice_mode":"off"}"#
    }.joined(separator: ",")
    private static let waitingJSON = #"""
    {"items":[{"kind":"reminder","id":"\#(reminderID)","instance":"wisp","title":"Call back","at":"\#(firing)","rev":7},
              {"kind":"approval","id":"a1","instance":"tundra","title":"Move event"}],
     "count":2,"by_instance":{"wisp":1,"tundra":1}}
    """#

    private static func reminder(_ id: String = reminderID, fire: String? = firing,
                                 due: Bool = true, status: String = "open") -> String {
        let stamp = fire.map { "\"\($0)\"" } ?? "null"
        return #"""
        {"id":"\#(id)","instance":"wisp","title":"Call back","due_at":"\#(firing)","fire_at":\#(stamp),
         "due":\#(due),"status":"\#(status)","notify_operator":true,"created_by":"instance","rev":7}
        """#
    }

    private static func reminders(_ rows: String...) -> StubServer.Response {
        .json(200, #"{"reminders":[\#(rows.joined(separator: ","))],"due":0,"open":\#(rows.count),"enabled":["wisp"]}"#)
    }

    private static func answer(_ request: StubServer.Request, waiting: Bool = true) throws -> StubServer.Response {
        switch (request.method, request.path) {
        case ("GET", "/app/v1/waiting"):
            .json(200, waiting ? waitingJSON : #"{"items":[],"count":0,"by_instance":{}}"#)
        case ("GET", "/app/v1/instances"):
            .json(200, #"{"instances":[\#(instanceJSON)],"badge":0}"#)
        case ("GET", remindersPath): reminders(reminder())
        case ("POST", pushPath): .json(200, #"{"on":true}"#)
        case ("POST", completePath):
            .json(200, #"{"reminder":\#(reminder(due: false, status: "done"))}"#)
        default: throw StubServer.NetworkDown()
        }
    }

    private struct Fixture {
        let file = FileManager.default.temporaryDirectory.appending(path: "widget-\(UUID()).json")
        let server: StubServer
        let store: MemoryCredentialStore
        var loader: WidgetLoader { WidgetLoader(store: store, file: file, session: server.session) }
        var posts: [StubServer.Request] { server.requests.filter { $0.method == "POST" } }
        var exists: Bool { FileManager.default.fileExists(atPath: file.path) }

        init(answer: @escaping @Sendable (StubServer.Request) throws -> StubServer.Response = { try WidgetSnapshotTests.answer($0) }) {
            server = StubServer(answer: answer)
            store = MemoryCredentialStore(server.credential)
        }

        func cleanUp() { try? FileManager.default.removeItem(at: file) }

        func fresh(now: Date = WidgetSnapshotTests.now) async throws -> WidgetSnapshot {
            let content = await loader.load(now: now)
            let snapshot = try #require(loader.keptSnapshot())
            #expect(content == .snapshot(snapshot, unreachable: false))
            #expect(snapshot.fetchedAt == now)
            return snapshot
        }

        func register(_ token: Data = Data([0x00, 0xab, 0xff]), at now: Date = WidgetSnapshotTests.now) async {
            await loader.register(token: token, environment: .sandbox, topic: "test.widgets", now: now)
        }
    }

    @Test func loadKeepsWaitingAndInstancesAcrossLoaders() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let loader = f.loader
        let content = await loader.load(now: Self.now)
        let snapshot = try #require(f.loader.keptSnapshot())
        #expect(content == .snapshot(snapshot, unreachable: false))
        #expect(snapshot.fetchedAt == Self.now)
        #expect(snapshot.waiting.map(\.id) == ["reminder:\(Self.reminderID)", "approval:a1"])
        #expect(snapshot.waiting.map(\.instance) == ["wisp", "tundra"])
        #expect(snapshot.instances.map(\.name) == ["wisp", "tundra"])
        #expect(f.exists)
    }

    @Test func networkFailureKeepsTheOriginalSnapshot() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        f.server.setAnswer { _ in throw StubServer.NetworkDown() }
        #expect(await f.loader.load(now: Self.now.addingTimeInterval(60)) == .snapshot(snapshot, unreachable: true))
        #expect(f.loader.keptSnapshot() == snapshot)
    }

    @Test func loadingTheSnapshotPrunesOnlyExpiredPageTextFromDisk() async throws {
        let f = Fixture { request in
            if request.path == "/app/v1/widget/wisp" {
                let text = request.query("slug") == "old" ? "Old page text" : "Recent page text"
                return .json(200, #"{"kind":"artifact","title":"List","text":"\#(text)","items":[],"problem":""}"#)
            }
            return try Self.answer(request)
        }
        defer { f.cleanUp() }
        let old = try #require(WidgetPageRef(id: "wisp/old"))
        let recent = try #require(WidgetPageRef(id: "wisp/recent"))
        let later = Self.now.addingTimeInterval(31 * 24 * 60 * 60)
        _ = await f.loader.loadPage(old, now: Self.now)
        // Before the old page expires: loading a page prunes too.
        _ = await f.loader.loadPage(recent, now: later.addingTimeInterval(-2 * 24 * 60 * 60))
        let before = try String(contentsOf: f.file, encoding: .utf8)
        #expect(before.contains("Old page text"))
        #expect(before.contains("Recent page text"))

        _ = try await f.fresh(now: later)
        let after = try String(contentsOf: f.file, encoding: .utf8)
        #expect(!after.contains("Old page text"))
        #expect(after.contains("Recent page text"))
    }

    @Test func networkFailureWithoutAKeptFileIsUnavailable() async {
        let f = Fixture { _ in throw StubServer.NetworkDown() }
        defer { f.cleanUp() }
        #expect(await f.loader.load(now: Self.now) == .unavailable)
        #expect(f.loader.keptSnapshot() == nil)
    }

    @Test(arguments: [true, false])
    func anotherPairingCannotReadTheSnapshot(changeHost: Bool) async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = try await f.fresh()
        let other = StubServer { _ in throw StubServer.NetworkDown() }
        var credential = f.server.credential
        if changeHost { credential.baseURL = other.baseURL }
        else { credential.device = "0123456789abcdef" }
        try f.store.save(credential)
        f.server.setAnswer { _ in throw StubServer.NetworkDown() }
        #expect(f.loader.keptSnapshot() == nil)
        #expect(await f.loader.load(now: Self.now) == .unavailable)
    }

    @Test func noCredentialForgetsTheKeptFile() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = try await f.fresh()
        let requests = f.server.requests.count
        try f.store.delete()
        #expect(await f.loader.load(now: Self.now) == .notPaired)
        #expect(!f.exists)
        #expect(f.server.requests.count == requests)
    }

    @Test func unpairedAnswerForgetsTheKeptFile() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        _ = try await f.fresh()
        f.server.setAnswer { _ in .json(401, #"{"error":{"code":"unpaired","message":"Pair this device again."}}"#) }
        #expect(await f.loader.load(now: Self.now) == .notPaired)
        #expect(!f.exists)
        #expect(f.loader.keptSnapshot() == nil)
    }

    @Test func serverErrorKeepsTheSnapshot() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        f.server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Failed"}}"#) }
        #expect(await f.loader.load(now: Self.now.addingTimeInterval(60)) == .snapshot(snapshot, unreachable: true))
        #expect(f.loader.keptSnapshot() == snapshot)
    }

    @Test func remindersAreNotAskedForWhileAnythingWaits() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        #expect(snapshot.nextReminder == nil)
        #expect(!f.server.requests.contains { $0.path == Self.remindersPath })
    }

    @Test func nextReminderIsTheEarliestFutureActiveNonDueFiring() async throws {
        let f = Fixture { request in
            if request.path == Self.remindersPath {
                return Self.reminders(
                    Self.reminder("later", fire: "2026-11-30T10:40:00Z", due: false),
                    Self.reminder("finished", fire: "2026-11-30T10:01:00Z", due: false, status: "done"),
                    Self.reminder("due", fire: "2026-11-30T10:02:00Z"),
                    Self.reminder("past", due: false),
                    Self.reminder("now", fire: "2026-11-30T10:00:00Z", due: false),
                    Self.reminder("undated", fire: nil, due: false),
                    Self.reminder("next", fire: "2026-11-30T10:10:00Z", due: false, status: "snoozed"))
            }
            return try Self.answer(request, waiting: false)
        }
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        #expect(snapshot.waiting.isEmpty)
        #expect(snapshot.nextReminder == Self.now.addingTimeInterval(600))
        #expect(f.server.requests.filter { $0.path == Self.remindersPath }.map(\.method) == ["GET"])
    }

    @Test func failingRemindersRequestStillKeepsAFreshSnapshot() async throws {
        let f = Fixture { request in
            if request.path == Self.remindersPath { throw StubServer.NetworkDown() }
            return try Self.answer(request, waiting: false)
        }
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        #expect(snapshot.waiting.isEmpty)
        #expect(snapshot.instances.map(\.name) == ["wisp", "tundra"])
        #expect(snapshot.nextReminder == nil)
        #expect(f.server.requests.filter { $0.path == Self.remindersPath }.map(\.method) == ["GET"])
    }

    @Test func aSnoozedUndatedReminderCanBeTheNextFiring() async throws {
        let f = Fixture { request in
            if request.path == Self.remindersPath {
                return .json(200, #"""
                {"reminders":[\#(Self.reminder("later", fire: "2026-11-30T10:40:00Z", due: false))],
                 "undated":[{"id":"snoozed","title":"Call back","due_at":null,"fire_at":"2026-11-30T10:10:00Z",
                             "due":false,"status":"snoozed","notify_operator":true,"created_by":"operator","rev":7}],
                 "due":0,"open":1,"undated_open":1,"enabled":["wisp"]}
                """#)
            }
            return try Self.answer(request, waiting: false)
        }
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        #expect(snapshot.nextReminder == Self.now.addingTimeInterval(600))
    }

    @Test func registrationSendsHexAndRenewsAfterADay() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        await f.register()
        let post = try #require(f.posts.first)
        #expect(post.path == Self.pushPath)
        #expect(post.json as? [String: String] == ["token": "00abff", "env": "sandbox", "topic": "test.widgets"])
        await f.register(at: Self.now.addingTimeInterval(86_399))
        #expect(f.posts.count == 1)
        await f.register(at: Self.now.addingTimeInterval(86_400))
        #expect(f.posts.map(\.path) == [Self.pushPath, Self.pushPath])
        #expect(f.posts.last?.json as? [String: String] == post.json as? [String: String])
    }

    @Test func aNewTokenRegistersImmediately() async {
        let f = Fixture()
        defer { f.cleanUp() }
        await f.register()
        await f.register(Data([0xcd]))
        #expect(f.posts.map(\.path) == [Self.pushPath, Self.pushPath])
        #expect(f.posts.map { $0.json?["token"] as? String } == ["00abff", "cd"])
    }

    @Test func aNewPairingRegistersImmediately() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        await f.register()
        var credential = f.server.credential
        credential.device = "0123456789abcdef"
        try f.store.save(credential)
        await f.register()
        #expect(f.posts.map(\.path) == [Self.pushPath, Self.pushPath])
        #expect(f.posts.last?.header("Authorization") == credential.bearer)
    }

    @Test func failedRegistrationIsRetried() async {
        let f = Fixture { _ in .json(500, "{}") }
        defer { f.cleanUp() }
        await f.register()
        #expect(f.posts.count == 1)
        f.server.setAnswer { try Self.answer($0) }
        await f.register()
        #expect(f.posts.map(\.path) == [Self.pushPath, Self.pushPath])
        await f.register()
        #expect(f.posts.count == 2)
    }

    @Test func registrationAndSnapshotUpdatesPreserveEachOther() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        await f.register()
        #expect(f.loader.keptSnapshot() == snapshot)
        _ = try await f.fresh(now: Self.now.addingTimeInterval(60))
        await f.register(at: Self.now.addingTimeInterval(60))
        #expect(f.posts.map(\.path) == [Self.pushPath])
    }

    @Test func completingTheDisplayedFiringSendsItsRevisionAndRemovesIt() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        var expected = try await f.fresh()
        try #require(expected.waiting.contains { $0.itemID == Self.reminderID })
        try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: 7)
        #expect(f.posts.map(\.path) == [Self.completePath])
        #expect(f.posts.first?.json as? [String: Int] == ["expect_rev": 7])
        expected.waiting.removeAll { $0.itemID == Self.reminderID }
        #expect(f.loader.keptSnapshot() == expected)
    }

    @Test(arguments: ["moved", "notDue", "missing"])
    func staleFiringIsNotCompleted(change: String) async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        f.server.setAnswer { request in
            guard request.path == Self.remindersPath else { return try Self.answer(request) }
            switch change {
            case "moved": return Self.reminders(Self.reminder(fire: "2026-11-30T09:58:00Z"))
            case "notDue": return Self.reminders(Self.reminder(due: false))
            default: return Self.reminders()
            }
        }
        try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: 7)
        #expect(f.posts.isEmpty)
        #expect(f.server.requests.filter { $0.path == Self.remindersPath }.map(\.method) == ["GET"])
        #expect(f.loader.keptSnapshot() == snapshot)
    }

    /// Its title can change while its time does not: the tick is for what the widget showed.
    @Test func aReminderEditedSinceItWasShownIsNotCompleted() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let shown = try await f.fresh()
        #expect(shown.waiting.first?.rev == 7)
        try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: 6)
        #expect(f.posts.isEmpty)
        try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: nil)
        #expect(f.posts.count == 1)         // an older server names no revision
    }

    @Test func anAnswerAskedForEarlierNeverReplacesANewerOneOrACompletion() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let newer = try await f.fresh(now: Self.now.addingTimeInterval(60))
        #expect(await f.loader.load(now: Self.now) == .snapshot(newer, unreachable: false))
        #expect(f.loader.keptSnapshot() == newer)
        try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: 7,
                                            now: Self.now.addingTimeInterval(120))
        _ = await f.loader.load(now: Self.now.addingTimeInterval(90))
        #expect(f.loader.keptSnapshot()?.waiting.map(\.kind) == ["approval"])
    }

    @Test func aPairingChangedDuringALoadGetsTheNewServersData() async throws {
        let other = StubServer { try Self.answer($0, waiting: false) }
        let f = Fixture()
        defer { f.cleanUp() }
        let store = f.store
        f.server.setAnswer { request in
            try store.save(other.credential)
            return try Self.answer(request)
        }
        guard case .snapshot(let snapshot, unreachable: false) = await f.loader.load(now: Self.now) else {
            Issue.record("no snapshot")
            return
        }
        #expect(snapshot.waiting.isEmpty)
        #expect(f.loader.keptSnapshot() == snapshot)
    }

    @Test func refusingCompletionLeavesTheSnapshot() async throws {
        let f = Fixture()
        defer { f.cleanUp() }
        let snapshot = try await f.fresh()
        f.server.setAnswer { request in
            if request.path == Self.completePath {
                return .json(409, #"{"error":{"code":"refused","message":"Reminder changed"}}"#)
            }
            return try Self.answer(request)
        }
        let error = await #expect(throws: APIError.self) {
            try await f.loader.completeReminder(Self.reminderID, firedAt: SHAFTJSON.parseStamp(Self.firing), rev: 7)
        }
        #expect(error?.status == 409)
        #expect(f.posts.map(\.path) == [Self.completePath])
        #expect(f.loader.keptSnapshot() == snapshot)
    }

    @Test func instanceSelectionUsesTheFirstOrTheNamedRow() throws {
        let data = Data(#"{"instances":[\#(Self.instanceJSON)],"badge":0}"#.utf8)
        let instances = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: data).instances
        var snapshot = WidgetSnapshot(fetchedAt: Self.now, waiting: [], instances: instances)
        #expect(snapshot.instance(nil)?.name == "wisp")
        #expect(snapshot.instance("tundra")?.name == "tundra")
        snapshot.instances.removeLast()
        #expect(snapshot.instance("tundra") == nil)
    }

    private static func item(_ kind: String, id: String = "a1") -> WaitingItem {
        WaitingItem(kind: kind, itemID: id, instance: "wisp", title: "Waiting", cid: "web-abc123")
    }

    @Test func waitingCountsUseKindOrderOmitZerosAndCollectUnknownKinds() {
        let snapshot = WidgetSnapshot(fetchedAt: Self.now, waiting: [
            Self.item("reminder"), Self.item("new"), Self.item("approval"),
            Self.item("approval", id: "a2"), Self.item("another_new"),
            Self.item("ssh"), Self.item("login"), Self.item("ssh", id: "h-example"),
        ], instances: [])
        #expect(snapshot.waitingByKind.map(\.kind) == [.approval, .reminder, .login, .ssh, nil])
        #expect(snapshot.waitingByKind.map(\.count) == [2, 1, 1, 2, 2])
    }

    @Test func highlightsShowOneOfEachKindBeforeASecondADueReminderFirst() {
        let snapshot = WidgetSnapshot(fetchedAt: Self.now, waiting: [
            Self.item("approval"), Self.item("approval", id: "a2"), Self.item("question"), Self.item("reminder"),
            Self.item("ssh"), Self.item("meeting", id: "m-example"), Self.item("contact"), Self.item("login"),
        ], instances: [])
        #expect(snapshot.highlights(2).map(\.kind) == ["reminder", "approval"])
        #expect(snapshot.highlights(9).map(\.kind) ==
                ["reminder", "approval", "question", "contact", "login", "ssh", "meeting", "approval"])
        #expect(snapshot.highlights(0).isEmpty)
    }

    @Test func linksLeadToEachWaitingItemsDestination() {
        #expect(AppLinks.link(to: Self.item("approval")).absoluteString == "shaft://approval/a1")
        #expect(AppLinks.link(to: Self.item("question")).absoluteString == "shaft://chat/wisp/web-abc123")
        #expect(AppLinks.link(to: Self.item("reminder", id: Self.reminderID)).absoluteString == "shaft://reminder/\(Self.reminderID)")
        #expect(AppLinks.link(to: Self.item("contact")).absoluteString == "shaft://contacts?contacts=1")
        #expect(AppLinks.link(to: Self.item("login")) == AppLinks.waiting)
        #expect(AppLinks.link(to: Self.item("ssh")) == AppLinks.waiting)
        #expect(AppLinks.link(to: Self.item("new")).absoluteString == "shaft://waiting")
    }

    @Test func destinationsRoundTripThroughLinks() {
        let meeting = AppLinks.link(to: Self.item("meeting", id: "m-example"))
        #expect(meeting.absoluteString == "shaft://meeting/m-example")
        #expect(AppLinks.destination(in: meeting) == .meeting("m-example"))
        #expect(AppLinks.destination(in: AppLinks.waiting) == .waiting)
        #expect(AppLinks.destination(in: AppLinks.link(to: Self.item("approval"))) == .approval("a1"))
        #expect(AppLinks.destination(in: AppLinks.link(to: Self.item("reminder", id: Self.reminderID))) == .reminder(Self.reminderID))
    }

    @Test(arguments: ["shaft://chat/wisp", "https://waiting", "shaft://reminder/", "shaft://reminder/a/b", "shaft://reminder/.."])
    func invalidDestinationsAreRejected(address: String) throws {
        #expect(AppLinks.destination(in: try #require(URL(string: address))) == nil)
    }

    @Test func contactsLinkOpensContacts() {
        #expect(AppLinks.opensContacts(AppLinks.contacts))
    }

    @Test func chatStartExpiresAfterFifteenSeconds() {
        let request = ChatStartRequest(instance: "wisp", start: .talk, asked: Self.now)
        #expect(request.stands(now: Self.now))
        #expect(request.stands(now: Self.now.addingTimeInterval(14)))
        #expect(!request.stands(now: Self.now.addingTimeInterval(15)))
    }

    @MainActor
    private static func model(_ credential: ServerCredential?) -> AppModel {
        let directory = FileManager.default.temporaryDirectory.appending(path: "widget-model-\(UUID())")
        return AppModel(session: SHAFTSession(pairing: PairingStore(store: MemoryCredentialStore(credential)),
                                              outbox: try! Outbox(directory: directory),
                                              drafts: DraftStore(directory: directory)))
    }

    @MainActor
    @Test func startingAChatOnlySelectsAnInstanceWhenNamed() {
        let model = Self.model(StubServer { _ in throw StubServer.NetworkDown() }.credential)
        let unnamed = ChatStartRequest(instance: nil, start: .write)
        model.start(unnamed)
        #expect(model.startChat == unnamed)
        #expect(model.openChat == nil)
        let named = ChatStartRequest(instance: "tundra", start: .dictate)
        model.start(named)
        #expect(model.startChat == named)
        #expect(model.openChat == ChatTarget(instance: "tundra"))
    }

    @MainActor
    @Test func nothingWaitsToStartWithoutAPairing() {
        let model = Self.model(nil)
        model.start(ChatStartRequest(instance: "tundra", start: .talk))
        #expect(model.startChat == nil && model.openChat == nil)
    }

    /// Any app can open a `shaft://` link: only one made with this pairing may start the microphone.
    @Test func aStartLinkWorksOnlyWithThisPairingsKey() throws {
        let credential = StubServer { _ in throw StubServer.NetworkDown() }.credential
        let url = try #require(ChatStartLink.url(.talk, instance: "wisp", credential: credential))
        #expect(!url.absoluteString.contains(credential.secret))
        let request = try #require(ChatStartLink.request(from: url, credential: credential))
        #expect(request.start == .talk && request.instance == "wisp")
        let any = try #require(ChatStartLink.url(.talk, instance: nil, credential: credential))
        #expect(ChatStartLink.request(from: any, credential: credential)?.instance == nil)
        var other = credential
        other.secret = "another"
        #expect(ChatStartLink.request(from: url, credential: other) == nil)
        for text in ["shaft://start/talk", "shaft://start/talk?key=", "shaft://start/talk?instance=wisp&key=00"] {
            let link = try #require(URL(string: text))
            #expect(ChatStartLink.matches(link) && ChatStartLink.request(from: link, credential: credential) == nil)
        }
    }

    @Test func anAimedRequestKeepsItsIdentityAndItsAge() {
        let request = ChatStartRequest(instance: nil, start: .dictate, asked: Self.now)
        let aimed = request.aimed(at: "wisp", .thread("web-a"))
        #expect(aimed.id == request.id && aimed.start == .dictate)
        #expect(aimed.instance == "wisp" && aimed.chat == .thread("web-a"))
        #expect(!aimed.stands(now: Self.now.addingTimeInterval(15)))
    }

    @MainActor
    @Test func openingADestinationSetsItsMatchingRequest() {
        let model = AppModel(start: { throw StubServer.NetworkDown() })
        model.open(.waiting)
        #expect(model.openWaiting)
        #expect(model.openReminder == nil && model.openApproval == nil)
        model.openWaiting = false
        model.open(.reminder(Self.reminderID))
        #expect(model.openReminder == Self.reminderID)
        #expect(!model.openWaiting && model.openApproval == nil)
        model.openReminder = nil
        model.open(.approval("a1"))
        #expect(model.openApproval == "a1")
        #expect(!model.openWaiting && model.openReminder == nil)
    }
}

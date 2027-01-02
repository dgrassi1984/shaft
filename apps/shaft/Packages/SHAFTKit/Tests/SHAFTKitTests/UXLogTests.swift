import CoreFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct UXLogTests {
    @Test func offKeepsNothingAndTurningOffPurges() throws {
        let fixture = UXFixture()
        let log = fixture.makeLog()
        #expect(!log.isOn)
        log.record(.control, "button", ["via": .word("key")])
        let token = try #require(log.screenIn("work"))
        log.screenOut(token)
        log.background()
        log.flush()
        #expect(log.waitingCount == 0)
        #expect(try fixture.files().isEmpty)

        log.setOn(true)
        log.record(.control, "button")
        log.flush()
        #expect(try fixture.rows().map { $0["n"] as? String } == ["start", "enabled", "button"])
        log.record(.control, "link")
        log.setOn(false)
        log.flush()
        #expect(log.waitingCount == 0)
        #expect(try fixture.files().isEmpty)
    }

    @Test func visibleScreensReturnWhenRecordingIsEnabled() throws {
        let fixture = UXFixture()
        let log = fixture.makeLog()
        let work = try #require(log.screenIn("work", surface: .ipad))
        let detail = try #require(log.screenIn("detail", surface: .ipad))
        let settings = try #require(log.screenIn("settings", surface: .mac))
        fixture.time.set(2)
        log.setOn(true)
        log.flush()
        let first = try fixture.rows()
        #expect(first.compactMap { $0["n"] as? String } == ["start", "enabled", "work", "detail", "settings"])
        #expect(first.dropFirst(2).compactMap { $0["srf"] as? String } == ["ipad", "ipad", "mac"])

        log.setOn(false)
        log.screenOut(detail)
        log.screenOut(settings)
        log.flush()
        #expect(try fixture.files().isEmpty)
        fixture.time.set(10)
        log.setOn(true)
        log.setOn(true)
        log.record(.control, "button", surface: .ipad)
        fixture.time.set(11)
        log.screenOut(work)
        log.flush()

        let rows = try fixture.rows()
        #expect(rows.compactMap { $0["n"] as? String } == ["enabled", "work", "button", "work"])
        #expect(rows.first { $0["n"] as? String == "button" }?["scr"] as? String == "work")
        #expect(rows.last?["ms"] as? Int == 1_000)
    }

    @Test(arguments: [false, true])
    func loadingAndContentOfTheSameScreenDoNotCreateGhostVisits(reenable: Bool) throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let loading = log.screenIn("reminders", surface: .iphone)
        fixture.time.set(0.25)
        let content = log.screenIn("reminders", surface: .iphone)
        #expect(loading != content)
        let otherSurface = log.screenIn("reminders", surface: .carplay)
        if reenable {
            log.setOn(false)
            fixture.time.set(0.5)
            log.setOn(true)
        }
        fixture.time.set(1)
        let secondVisit = log.screenIn("reminders", surface: .iphone)
        log.screenOut(loading)
        log.screenOut(loading)
        fixture.time.set(2)
        log.screenOut(secondVisit)
        fixture.time.set(3)
        log.screenOut(content)
        log.screenOut(otherSurface)
        log.flush()

        let screens = try fixture.rows().filter { $0["k"] as? String == "screen" }
        #expect(screens.compactMap { ($0["f"] as? [String: String])?["phase"] } ==
                ["in", "in", "in", "out", "out", "out"])
        #expect(screens.compactMap { $0["srf"] as? String } ==
                ["iphone", "carplay", "iphone", "iphone", "iphone", "carplay"])
        #expect(screens.compactMap { $0["ms"] as? Int } == [1_000, reenable ? 2_500 : 3_000, reenable ? 2_500 : 2_750])
    }

    @Test func wireShapeAndRestartReuseDiskButRotateSession() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let token = log.screenIn("work", surface: .ipad)
        log.record(.control, "button", ms: Int.max, title: UXTitle(catalogKey: "Delete %@?"),
                   at: UXPlace(file: "SHAFT/WorkScreen.swift", line: 212, function: "body"), surface: .ipad,
                   ["via": .word("key"), "on": .flag(true), "x": .number(1.25), "y": .int(3),
                    "bad": .word("two words"), "huge": .number(.infinity), "9bad": .flag(false)])
        log.record(.control, "bad!name")
        log.screenOut(token)
        log.flush()
        let original = try fixture.rows()
        #expect(original.count == 4)
        #expect(original.map { $0["q"] as? Int } == [0, 1, 2, 3])
        #expect(original[2]["title"] as? String == "Delete %@?")
        #expect(original[2]["at"] as? String == "WorkScreen.swift:212 body")
        #expect(original[2]["scr"] as? String == "work")
        #expect(original[2]["srf"] as? String == "ipad")
        #expect(original[2]["ms"] as? Int == 86_400_000)
        #expect((original[2]["f"] as? [String: Any])?.count == 4)
        #expect(UXTitle(catalogKey: "a\nb") == nil)
        #expect(UXTitle(catalogKey: "") == nil)
        #expect(UXTitle(catalogKey: String(repeating: "a", count: 121)) == nil)

        let reopened = fixture.makeLog()
        #expect(reopened.waitingCount == original.count)
        // The wall clock can move back between launches.
        fixture.time.set(-10)
        reopened.record(.notice, "widget")
        reopened.flush()
        let rows = try fixture.rows()
        #expect(rows.count == 6)
        #expect(rows[4]["s"] as? String != rows[0]["s"] as? String)
        #expect(rows[4]["q"] as? Int == 0)
        #expect(rows[5]["n"] as? String == "widget")
    }

    @Test func screenTimeAndSessionRotationUseMonotonicTime() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let token = log.screenIn("work")
        fixture.time.set(2)
        log.background()
        fixture.time.set(12)
        log.foreground()
        fixture.time.set(15)
        log.background()
        fixture.time.set(315)
        log.foreground()
        fixture.time.set(316)
        log.screenOut(token)
        log.flush()

        let rows = try fixture.rows()
        let screens = rows.filter { $0["k"] as? String == "screen" }
        #expect(screens.count == 2)
        #expect((screens[0]["f"] as? [String: String])?["phase"] == "in")
        #expect(screens[0]["ms"] == nil)
        #expect((screens[1]["f"] as? [String: String])?["phase"] == "out")
        #expect(screens[1]["ms"] as? Int == 6_000)
        let sessions = rows.filter { $0["n"] as? String == "start" }
        #expect(sessions.count == 2)
        #expect(sessions[0]["s"] as? String != sessions[1]["s"] as? String)
        #expect((sessions[0]["f"] as? [String: Bool])?["cold"] == true)
        #expect((sessions[1]["f"] as? [String: Bool])?["cold"] == false)
    }

    @Test func carOnlyPresenceAndPhoneHandoffsKeepOneSessionAndAccountForBothSurfaces() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.surface = .iphone
        log.background()
        let foregrounds = UXTestClock()
        log.observe(change: {}, foreground: { foregrounds.set(foregrounds.read() + 1) })
        fixture.time.set(10)
        log.foreground(on: .carplay)
        log.foreground(on: .carplay)
        log.record(.control, "button", surface: .ipad)
        log.recordRequest(method: "GET", path: "/app/v1/status", ms: 10, status: nil, bytes: 0)
        fixture.time.set(11)
        log.recordRequest(method: "GET", path: "/app/v1/status", ms: 300, status: 200, bytes: 0)
        log.recordStall(ms: 200, startedAt: 10.5)
        fixture.time.set(12)
        log.foreground(on: .iphone)
        fixture.time.set(15)
        log.foreground(on: .carplay)
        fixture.time.set(19)
        log.background()

        let rows = try fixture.rows()
        let intervals = rows.filter { ["foreground", "background"].contains($0["n"] as? String ?? "") }
        let backgrounds = intervals.filter { $0["n"] as? String == "background" }.dropFirst()
        #expect(backgrounds.compactMap { $0["ms"] as? Int } == [2_000, 3_000, 4_000])
        #expect(intervals.dropFirst().compactMap { $0["srf"] as? String } ==
                ["carplay", "carplay", "iphone", "iphone", "carplay", "carplay"])
        #expect(Set(rows.compactMap { $0["s"] as? String }).count == 1)
        #expect(foregrounds.read() == 1)
        let implicit = rows.filter { ["request", "wait", "stall"].contains($0["k"] as? String ?? "") }
        #expect(implicit.compactMap { $0["srf"] as? String } == Array(repeating: "carplay", count: 4))
        #expect(rows.first { $0["n"] as? String == "button" }?["srf"] as? String == "ipad")
    }

    @Test func concurrentRecordsHaveUniqueSequencesAndBoundedBatches() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        DispatchQueue.concurrentPerform(iterations: 1_000) { index in
            log.record(.control, "button", ["index": .int(index)])
        }
        log.flush()

        let rows = try fixture.rows()
        #expect(rows.count == 1_001)
        #expect(rows.compactMap { $0["q"] as? Int } == Array(0...1_000))
        let indices = rows.compactMap { ($0["f"] as? [String: Int])?["index"] }
        #expect(Set(indices) == Set(0..<1_000))
    }

    @MainActor @Test func timerWritesAShortBatch() async throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.record(.notice, "widget")
        #expect(await eventually { (try? fixture.files().count) == 1 })
        #expect(try fixture.rows().count == 2)
    }

    /// Each write made a file of its own: a minute of use was thirty requests (review 2026-12-24).
    @Test func writesFillOneSegmentUntilItIsClosed() throws {
        let fixture = UXFixture()
        fixture.defaults.set(true, forKey: "uxlog.override")
        let log = fixture.makeLog()
        for _ in 0..<3 {
            log.record(.control, "button")
            log.flush()
        }
        #expect(try fixture.files().count == 1)
        #expect(try fixture.rows().count == 4)            // with the session's start
        let first = log.closeSegment()
        log.record(.control, "link")
        log.flush()
        #expect(try fixture.files().count == 2)
        #expect(log.oldestSegment?.batch == first)
        #expect(log.oldestSegment?.count == 4)
        for _ in 0..<450 { log.record(.control, "button") }
        log.flush()
        #expect(try fixture.files().count == 4)           // 4, then 200 + 200 + 51
    }

    @Test func capEvictsOldestBatches() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog(limit: 500)
        var first: URL?
        for index in 0..<12 {
            log.record(.control, "button", ["index": .int(index)])
            _ = log.closeSegment()
            let files = try fixture.files()
            if index == 0 { first = files.first }
            let bytes = try files.reduce(0) { try $0 + Data(contentsOf: $1).count }
            #expect(bytes <= 500)
            let rows = try fixture.rows()
            #expect((rows.last?["f"] as? [String: Int])?["index"] == index)
        }
        #expect(try !fixture.files().contains(#require(first)))
    }

    @Test func requestTemplatingAndPollFiltering() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.recordRequest(method: "GET", path: "/app/v1/chat/private-agent/cid-991/feed?op=me@example.com", ms: 314,
                          status: 200, bytes: 1_024)
        log.recordRequest(method: "GET", path: "/app/v1/file/notes/quarterly%20review.txt/me@example.com", ms: 99,
                          status: 403, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=25&since=private", ms: 25_000,
                          status: 304, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=25&since=private", ms: 25_000,
                          status: nil, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=0&since=private", ms: 1_001,
                          status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/screen/work?host=mac&wait=25&idle=3", ms: 25_012, status: 200,
                          bytes: 17)
        log.recordRequest(method: "GET", path: "/app/v1/waiting", ms: 1_000, status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/unread", ms: 1_001, status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/instances", ms: 249, status: 200, bytes: 0)
        log.recordRequest(method: "POST", path: "/app/v1/chat/example/seen", ms: 5, status: 200, bytes: 0)
        log.recordRequest(method: "POST", path: "/app/v1/ux?private=1", ms: 1, status: 500, bytes: 0)
        log.flush()

        let requests = try fixture.rows().filter { $0["k"] as? String == "request" }
        #expect(requests.compactMap { $0["n"] as? String } ==
                ["GET /chat/*/*/feed", "GET /file/*/*/*", "GET /chat/*/*", "GET /chat/*/*", "GET /unread", "POST /chat/*/seen"])
        #expect((requests[0]["f"] as? [String: Any])?["kb"] as? Double == 1)
        #expect((requests[2]["f"] as? [String: Any])?["failed"] as? Bool == true)
    }

    /// Bug 2026-12-24: a Mac window left behind the others logged a stall a second, on a busy Mac.
    @Test func stallsCountOnlyIfThePassStartedInTheCurrentForeground() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.foreground()
        log.recordStall(ms: 200, startedAt: 0)
        log.background()
        log.recordStall(ms: 300, startedAt: 0)
        fixture.time.set(2_091)
        log.foreground()
        log.recordStall(ms: 2_091_000, startedAt: 0)
        log.recordStall(ms: 400, startedAt: 2_091)
        log.flush()
        let stalls = try fixture.rows().filter { $0["k"] as? String == "stall" }
        #expect(stalls.compactMap { $0["ms"] as? Int } == [200, 400])
    }

    /// Bug 2026-12-24: without the server, every poll of every few seconds left five failed rows.
    @Test func anOutageIsOneFailureAndItsLength() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        for second in 0..<30 {
            fixture.time.set(Double(second))
            log.recordRequest(method: "GET", path: "/app/v1/instances", ms: 2, status: nil, bytes: 0)
        }
        log.recordRequest(method: "POST", path: "/app/v1/chat/example/seen", ms: 2, status: nil, bytes: 0)
        fixture.time.set(40)
        log.recordRequest(method: "GET", path: "/app/v1/instances", ms: 2, status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/instances", ms: 2, status: 200, bytes: 0)
        log.flush()

        let rows = try fixture.rows().filter { ["request", "wait"].contains($0["k"] as? String) }
        #expect(rows.compactMap { $0["n"] as? String } == ["GET /instances", "POST /chat/*/seen", "offline"])
        #expect(rows.last?["ms"] as? Int == 40_000)
    }

    @Test func carConnectionHasItsOwnRouteName() {
        #expect(UXRequest.event(method: "POST", path: "/app/v1/location/car", ms: 14, status: 200, bytes: 0)?.name
                == "POST /location/car")
    }

    @Test(arguments: ["calendar", "work", "upcoming", "report", "stream", "clients", "car"])
    func routeWordsInIdentifiersAreTemplated(_ identifier: String) {
        let templates = """
            /access/* /approvals/*/approve /approvals/*/decline /approvals/*/overreach /artifacts/* /artifacts/*/delete
            /artifacts/*/rename /artifacts/*/pin /artifacts/*/seen /artifacts/*/page /artifacts/*/word /artifacts/*/state
            /artifacts/*/deck /artifacts/*/deck/image /artifacts/*/deck/versions /artifacts/*/deck/version
            /artifacts/*/deck/restore /artifacts/*/deck/google /calendar/* /calendar/*/thread /calendar/*/mute
            /chat/* /chat/*/model /chat/*/reopen /chat/*/new /chat/*/rename /chat/*/card /chat/*/answer
            /chat/*/mail-draft /chat/*/send /chat/*/unqueue /chat/*/requeue /chat/*/uncycle /chat/*/recycle /chat/*/stop
            /chat/*/voice/warm /chat/*/voice/heard /chat/*/voice/position /chat/*/voice/log /chat/*/voice/results /chat/*/end
            /chat/*/clear /chat/*/react /chat/*/seen /chat/*/away /chat/*/stream /chat/*/cowork
            /chat-models/* /chats/* /commitments/* /contacts/*/confirm /contacts/*/edit /contacts/*/block
            /contacts/*/unblock /contacts/*/remove /contacts/*/reinvite /contacts/*/topics /contacts/*/topics/*
            /contacts/*/topics/*/remove /contacts/*/topics/*/share /contacts/*/topics/*/document /contacts/*/messages
            /contacts/*/messages/*/approve /contacts/*/messages/*/reject /contacts/*/messages/*/dismiss
            /cycles/* /cycles/*/* /docs/* /docs/*/pin /docs/*/doc /docs/*/rename /docs/*/raw /docs/*/word /docs/*/google
            /docs/*/save /docs/*/versions /docs/*/version /docs/*/restore /docs/*/suggestion /docs/*/overwritten
            /docs/*/suggest /docs/*/delete /docs/*/favorite /docs/*/seen /docs/*/comment /docs/*/comment/edit
            /docs/*/comment/delete /docs/*/comment/send /docs/*/comment/state /feedback/* /file/*/*/* /from/*
            /google/*/labels /google/*/documents /google/*/calendars /google/*/login /instances/*/delete /keys/* /keys/*/account /keys/*/delete /keys/*/reveal
            /map/* /map/*/usual /map/*/forget /meetings/* /meetings/*/chunk/* /meetings/*/upload
            /meetings/*/finish /meetings/*/reprocess /meetings/*/audio /meetings/*/speakers /meetings/*/clip
            /meetings/*/transcript.md /meetings/*/transcript.txt /messengers/*/chats /notes/* /orders/* /orders/*/drop
            /plan/* /receipts/* /reminders/*/complete /reminders/*/snooze /reminders/*/cancel /reminders/*/reopen
            /reminders/*/update /services/*/restart
            /settings/* /settings/*/pause /settings/*/resume /setup/telegram/status/* /setup/telegram/pair/*
            /setup/autonomy/* /setup/hello/* /speakers/* /speakers/*/rename /threads/* /threads/*/pin
            /threads/*/move /threads/*/sort /threads/*/groups/create /threads/*/groups/rename /threads/*/groups/move
            /threads/*/groups/delete /threads/*/groups/assign /threads/*/groups/*/context
            /threads/*/groups/*/context/instructions /threads/*/groups/*/context/source /threads/*/groups/*/context/file
            /threads/*/groups/*/context/source-remove /threads/*/groups/*/context/decision
            /threads/*/groups/*/context/decision-edit /threads/*/groups/*/context/decision-remove
            /threads/*/groups/*/context/person /threads/*/groups/*/context/person-edit
            /threads/*/groups/*/context/person-remove /threads/*/groups/*/context/question
            /threads/*/groups/*/context/question-edit /threads/*/groups/*/context/question-remove
            /threads/*/groups/*/context/replaced-remove /threads/*/groups/*/context/proposal-accept
            /threads/*/groups/*/context/proposal-dismiss /urgent-alerts/* /urgent-alerts/*/cancel
            /usage/* /voices/* /voices/*/proposals/* /work/* /work/*/* /work-group/* /waits/*/close
            """
        func check(_ template: String, method: String, query: String = "") {
            let path = "/app/v1" + template.replacingOccurrences(of: "*", with: identifier) + query
            let event = UXRequest.event(method: method, path: path, ms: 14, status: 500, bytes: 0)
            #expect(event?.name == "\(method) \(template)", "\(method) \(path)")
        }
        for template in templates.split(whereSeparator: \.isWhitespace) {
            check(String(template), method: "POST")
        }
        check("/chat/*/*", method: "GET", query: "?wait=0&watch=1")
        check("/meetings/*", method: "GET", query: "?page=0")
        check("/google/clients", method: "GET")
    }

    @Test func accountRevealAndChangeLogOnlyTemplatedRoutesWithoutSecrets() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let token = log.screenIn("settings.instance.account")
        log.record(.control, "button", title: UXTitle(catalogKey: "Show"))
        log.recordRequest(method: "POST", path: "/app/v1/keys/tundra/reveal", ms: 18, status: 200, bytes: 92)
        log.record(.control, "button", title: UXTitle(catalogKey: "Copy"))
        log.record(.control, "button", title: UXTitle(catalogKey: "Hide"))
        log.recordRequest(method: "POST", path: "/app/v1/keys/tundra/account", ms: 24, status: 200, bytes: 512)
        log.screenOut(token)
        log.flush()

        let requests = try fixture.rows().filter { $0["k"] as? String == "request" }
        #expect(requests.compactMap { $0["n"] as? String } == ["POST /keys/*/reveal", "POST /keys/*/account"])
        let raw = try fixture.files().map { try String(contentsOf: $0, encoding: .utf8) }.joined(separator: "\n")
        for forbidden in ["tundra", "sitter", "operator@example.com", "Ex4mple-S1tter!9876"] {
            #expect(!raw.contains(forbidden))
        }
    }

    @Test(arguments: [UXSurface.iphone, .carplay])
    func onlyLocalSendsProduceReplyWaits(on surface: UXSurface) throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let server = URL(string: "https://example.com")!
        let message = OutgoingMessage(text: "example", mode: .now)
        log.surface = .iphone
        log.beginSend(message, instance: "example", server: server, surface: surface == .iphone ? nil : surface)
        fixture.time.set(1)
        log.acceptedSend(message.mid, server: server)
        fixture.time.set(2)
        let reply = Reply(started: Date(), activity: [], answer: "example", streamId: "reply-id",
                          watchMids: ["remote-send", message.mid])
        log.observeReply(Feed(instance: "example", partial: true, version: "", live: "", reply: reply, content: nil),
                         server: server)
        fixture.time.set(3)
        _ = log.observeStream(ChatStreamEvent(seq: 1, type: .end, reply: "reply-id"), instance: "example", server: server)
        _ = log.observeStream(ChatStreamEvent(seq: 1, type: .end, reply: "remote-reply"), instance: "example", server: server)
        log.flush()

        let waits = try fixture.rows().filter { $0["k"] as? String == "wait" }
        #expect(waits.compactMap { $0["n"] as? String } == ["send", "first_text", "reply"])
        #expect(waits.compactMap { $0["ms"] as? Int } == [1_000, 2_000, 3_000])
        #expect(waits.compactMap { $0["srf"] as? String } == Array(repeating: surface.rawValue, count: 3))
        #expect(waits.allSatisfy { $0["f"] == nil })
    }

    @Test func aFinishedMainReplyFirstSeenAllAtOnceKeepsBothWaitsAsLate() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let server = URL(string: "https://example.com")!
        let message = OutgoingMessage(text: "example", mode: .now, cid: "from")
        log.beginSend(message, instance: "example", server: server)
        fixture.time.set(1)
        log.acceptedSend(message.mid, server: server)
        fixture.time.set(4)
        let feed = """
        {"instance":"example","partial":false,"version":"v1","live":"","reply":null,
         "chat":{"id":"web-1","title":"example","state":"idle","created":"2026-12-24T17:00:00+01:00"},
         "archived":false,"earlier":0,"items":[
          {"key":"u0","type":"user","k":0,"ts":"2026-12-24T17:00:00+01:00","text":"example","mid":"\(message.mid)",
           "interjected":false,"via":null,"attachments":[],"edits":[],"deleted":[],"comments":[],"feedback":[],
           "reactions":[]},
          {"key":"a1","type":"assistant","k":1,"ts":"2026-12-24T17:00:04+01:00","content":"answer","activity":[],
           "incomplete":false,"failure":null,"docs":[],"artifacts":[],"answered":[],"opened":[],"rating":null,
           "reactions":[],"last":true}],
         "queued":[],"pending_feedback":[],"pending_edits":[],"mids":["\(message.mid)"],"last":null,
         "can_stop":false,"can_end":false,"can_clear":false}
        """
        log.observeReply(try SHAFTJSON.decoder().decode(Feed.self, from: Data(feed.utf8)), server: server)
        log.flush()

        let waits = try fixture.rows().filter { $0["k"] as? String == "wait" }
        #expect(waits.compactMap { $0["n"] as? String } == ["send", "first_text", "reply"])
        #expect(waits.compactMap { $0["ms"] as? Int } == [1_000, 4_000, 4_000])
        #expect(waits.dropFirst().compactMap { ($0["f"] as? [String: Bool])?["late"] } == [true, true])
    }

    /// The Mac app follows its chat behind other windows too: most of its replies end while another app is in front.
    /// With the window covered it stops: a reply found minutes later is late.
    @Test(arguments: [false, true]) func aReplyFollowedBehindOtherWindowsIsLateOnlyOnceCovered(covered: Bool) throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.pausesInBackground = false
        let server = URL(string: "https://example.com")!
        let message = OutgoingMessage(text: "example")
        log.beginSend(message, instance: "example", server: server)
        log.acceptedSend(message.mid, server: server)
        log.background()
        if covered { log.stoppedFollowing("example", server: server) }
        fixture.time.set(3)
        let reply = Reply(started: Date(), activity: [], answer: "example", watchMids: [message.mid])
        log.observeReply(Feed(instance: "example", partial: true, version: "", live: "", reply: reply, content: nil),
                         server: server)
        log.flush()

        let first = try #require(fixture.rows().first { $0["n"] as? String == "first_text" })
        #expect(first["ms"] as? Int == 3_000)
        #expect((first["f"] as? [String: Bool])?["late"] == (covered ? true : nil))
    }

    @Test(arguments: [false, true])
    func seeingTextAfterBackgroundMarksOnlyTheObservedWaitLate(streamed: Bool) throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        log.pausesInBackground = true
        let server = URL(string: "https://example.com")!
        let message = OutgoingMessage(text: "example")
        log.beginSend(message, instance: "example", server: server)
        log.acceptedSend(message.mid, server: server)
        fixture.time.set(1)
        log.background()
        fixture.time.set(2)
        if streamed {
            _ = log.observeStream(ChatStreamEvent(seq: 1, type: .draft, reply: "reply-id", text: "example"),
                                  instance: "example", server: server)
        }
        fixture.time.set(300)
        log.foreground()
        let reply = Reply(started: Date(), activity: [], answer: "example", streamId: "reply-id",
                          watchMids: [message.mid])
        log.observeReply(Feed(instance: "example", partial: true, version: "", live: "", reply: reply, content: nil),
                         server: server)
        fixture.time.set(301)
        _ = log.observeStream(ChatStreamEvent(seq: 2, type: .end, reply: "reply-id"),
                              instance: "example", server: server)
        log.flush()

        let waits = try fixture.rows().filter { ["first_text", "reply"].contains($0["n"] as? String ?? "") }
        #expect(waits.compactMap { $0["ms"] as? Int } == [streamed ? 2_000 : 300_000, 301_000])
        #expect(waits.map { ($0["f"] as? [String: Bool])?["late"] } == [streamed ? nil : true, nil])
    }

    @Test func voiceStreamInMainFetchesFromAndKeepsStreamTimes() async throws {
        let fixture = UXFixture(on: true)
        let clock = fixture.time
        let log = fixture.makeLog()
        let message = OutgoingMessage(text: "example", voice: true, cid: "from")
        let replyID = ChatStreamClientTests.reply
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/example/stream":
                #expect(request.query("cid") == "from")
                return .events(ChatStreamClientTests.draft(1, "example"), pieces: [ChatStreamClientTests.end(2)]) { _ in
                    #expect(await eventually(within: .seconds(5)) { log.waitingCount == 3 })
                    clock.set(5)
                }
            case "/app/v1/from/example":
                #expect(request.query("watch") == "0")
                clock.set(4)
                return .json(200, """
                {"instance":"example","partial":false,"version":"v1","live":"",
                 "reply":{"started":"2026-12-24T17:00:00+01:00","activity":[],"answer":"example",
                          "stream_id":"\(replyID)","watch_mids":["\(message.mid)"]},
                 "chat":{"id":"web-1","title":"example","state":"replying","created":"2026-12-24T17:00:00+01:00"},
                 "archived":false,"earlier":0,"items":[],"queued":[],"pending_feedback":[],"pending_edits":[],
                 "mids":["\(message.mid)"],"last":null,"can_stop":true,"can_end":false,"can_clear":false}
                """)
            default:
                return .json(404, "{}")
            }
        }
        log.beginSend(message, instance: "example", server: server.baseURL)
        clock.set(1)
        log.acceptedSend(message.mid, server: server.baseURL)
        clock.set(2)
        let stream = server.client.replyStream("example", after: 0, reply: nil, cid: "from", watch: true,
                                               exact: false, uxLog: log)
        for try await _ in stream {}
        log.flush()

        #expect(server.requests.map(\.path) == ["/app/v1/chat/example/stream", "/app/v1/from/example"])
        let waits = try fixture.rows().filter { $0["k"] as? String == "wait" }
        #expect(waits.compactMap { $0["n"] as? String } == ["send", "first_text", "reply"])
        #expect(waits.compactMap { $0["ms"] as? Int } == [1_000, 2_000, 5_000])
        #expect(waits.allSatisfy { $0["f"] == nil })
    }

    @Test func composerEditsClearTimingWhenRecordingIsOff() throws {
        let app = URL(filePath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: app.appending(path: "Shared/Composer/FieldDictation.swift"), encoding: .utf8)
        // FieldDictation belongs to the app targets, outside SHAFTKit.
        let clear = #"func clearComposeTiming\(\)\s*\{\s*firstTypedAt = nil\s+wroteDictation = false\s*\}"#
        let edit = #"func noteEdit\([^\n]*\{\s*let main = of\(chat\)\s*guard UXLog\.shared\.isOn else \{\s*main\.clearComposeTiming\(\)\s*return\s*\}"#
        let dictation = #"func writeDictation\([^\n]*\{[^\n]*\n(?:[^\n]*\n)*?\s*let main = Self\.of\(chat\)\s*if !UXLog\.shared\.isOn \{ main\.clearComposeTiming\(\) \}\s*else if"#
        for pattern in [clear, edit, dictation] {
            #expect(source.range(of: pattern, options: .regularExpression) != nil)
        }
    }
}

/// A copy of the wire constraints independent of the logger's encoders and checks.
func checkUXRow(_ row: [String: Any]) throws {
    let keys: Set = ["s", "q", "t", "k", "n", "srf", "scr", "at", "title", "ms", "f"]
    #expect(Set(row.keys).isSubset(of: keys))
    func matches(_ value: Any?, _ pattern: String) throws {
        let text = try #require(value as? String)
        #expect(text.range(of: "\\A" + pattern + "\\z", options: .regularExpression) != nil)
    }
    func integer(_ value: Any?) throws -> Int {
        let number = try #require(value as? NSNumber)
        #expect(CFGetTypeID(number) != CFBooleanGetTypeID())
        return try #require(value as? Int)
    }
    try matches(row["s"], "[0-9a-f]{16}")
    #expect(try integer(row["q"]) >= 0)
    _ = try integer(row["t"])
    try matches(row["k"], "session|screen|control|pointer|compose|wait|request|stall|voice|notice")
    try matches(row["srf"], "iphone|ipad|mac|carplay")
    try matches(row["n"], "[A-Za-z0-9_.:/* -]{1,80}")
    if let screen = row["scr"] { try matches(screen, "[A-Za-z0-9_.:/* -]{1,80}") }
    if let place = row["at"] { try matches(place, #"[A-Za-z0-9_+.-]+\.swift:\d+( [A-Za-z0-9_(): ]{1,80})?"#) }
    if let title = row["title"] {
        let text = try #require(title as? String)
        #expect((1...120).contains(text.unicodeScalars.count))
        #expect(text.range(of: #"[\p{C}\p{Zl}\p{Zp}]"#, options: .regularExpression) == nil)
    }
    if let duration = row["ms"] { #expect(try (0...86_400_000).contains(integer(duration))) }
    if let fields = row["f"] {
        let fields = try #require(fields as? [String: Any])
        #expect(fields.count <= 12)
        for (name, value) in fields {
            try matches(name, "[a-z][a-z0-9_]{0,23}")
            if let number = value as? NSNumber { #expect(number.doubleValue.isFinite) }
            else { try matches(value, "[A-Za-z0-9_.-]{1,40}") }
        }
    }
}

final class UXTestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var time: TimeInterval = 0

    func set(_ time: TimeInterval) { lock.withLock { self.time = time } }
    func read() -> TimeInterval { lock.withLock { time } }
}

final class UXFixture {
    let directory = FileManager.default.temporaryDirectory.appending(path: "ux-tests-\(UUID())")
    let suite = "UXTests.\(UUID())"
    let defaults: UserDefaults
    let time = UXTestClock()

    init(on: Bool = false) {
        defaults = UserDefaults(suiteName: suite)!
        if on { defaults.set(true, forKey: "uxlog.override") }
    }

    deinit {
        defaults.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: directory)
    }

    func makeLog(controlled: Bool = false, limit: Int? = nil) -> UXLog {
        let clock = time
        let now: @Sendable () -> Date = { Date(timeIntervalSince1970: 1_700_000_000 + clock.read()) }
        if let limit {
            return UXLog(directory: directory, defaults: defaults, controlled: controlled, diskLimit: limit,
                         now: now, uptime: clock.read)
        }
        if controlled {
            return UXLog(directory: directory, defaults: defaults, controlled: true, now: now, uptime: clock.read)
        }
        return UXLog(directory: directory, defaults: defaults, now: now, uptime: clock.read)
    }

    func files() throws -> [URL] {
        guard FileManager.default.fileExists(atPath: directory.path) else { return [] }
        return try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "jsonl" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
    }

    func rows() throws -> [[String: Any]] {
        try files().flatMap { file in
            let batch = file.deletingPathExtension().lastPathComponent.prefix { $0 != "_" }
            #expect(batch.range(of: #"\A[A-Za-z0-9-]{1,64}\z"#, options: .regularExpression) != nil)
            let lines = try Data(contentsOf: file).split(separator: 10)
            #expect((1...200).contains(lines.count))
            return try lines.map { line in
                let row = try #require(JSONSerialization.jsonObject(with: Data(line)) as? [String: Any])
                try checkUXRow(row)
                return row
            }
        }
    }
}

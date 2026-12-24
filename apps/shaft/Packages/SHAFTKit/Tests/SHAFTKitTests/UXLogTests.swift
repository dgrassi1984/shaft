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
        #expect(log.screenIn("work") == nil)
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
        #expect(await eventually(within: .seconds(5)) { (try? fixture.files().count) == 1 })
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
        log.recordRequest(method: "GET", path: "/app/v1/chat/private-agent/cid-991/feed?op=me@example.com", ms: 14,
                          status: 200, bytes: 1_024)
        log.recordRequest(method: "GET", path: "/app/v1/file/notes/quarterly%20review.txt/me@example.com", ms: 99,
                          status: 403, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=25&since=private", ms: 25_000,
                          status: 304, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=25&since=private", ms: 25_000,
                          status: nil, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/chat/chat/stream?wait=0&since=private", ms: 1_001,
                          status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/waiting", ms: 1_000, status: 200, bytes: 0)
        log.recordRequest(method: "GET", path: "/app/v1/unread", ms: 1_001, status: 200, bytes: 0)
        log.recordRequest(method: "POST", path: "/app/v1/ux?private=1", ms: 1, status: 500, bytes: 0)
        log.flush()

        let requests = try fixture.rows().filter { $0["k"] as? String == "request" }
        #expect(requests.compactMap { $0["n"] as? String } ==
                ["GET /chat/*/*/feed", "GET /file/*/*/*", "GET /chat/*/*", "GET /chat/*/*", "GET /unread"])
        #expect((requests[0]["f"] as? [String: Any])?["kb"] as? Double == 1)
        #expect((requests[2]["f"] as? [String: Any])?["failed"] as? Bool == true)
    }

    @Test func onlyLocalSendsProduceReplyWaits() throws {
        let fixture = UXFixture(on: true)
        let log = fixture.makeLog()
        let server = URL(string: "https://example.com")!
        let message = OutgoingMessage(text: "example", mode: .now)
        log.beginSend(message, instance: "example", server: server)
        fixture.time.set(1)
        log.acceptedSend(message.mid, cid: nil, server: server)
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
            let batch = file.deletingPathExtension().lastPathComponent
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

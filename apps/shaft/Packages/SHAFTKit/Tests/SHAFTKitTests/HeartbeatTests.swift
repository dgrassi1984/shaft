import Foundation
import Testing
@testable import SHAFTKit

struct HeartbeatTests {
    private static let wire = """
        {"instances":[{"name":"example","last_cycle":"2026-12-11T14:13:27+01:00","cycles_24h":52,
        "interval_s":1098,"windows":[{"hours":24,"input_tokens":91000000,"cached_tokens":81900000,"output_tokens":276000}],
        "hourly":[{"hour":"2026-12-11T14","input_tokens":12500000,"output_tokens":6200}]},
        {"name":"quiet","last_cycle":null,"interval_s":null}]}
        """
    private static let planWire = """
        {"instances":[{"name":"example","plan":{"provider":"Codex","windows":[
        {"name":"5 hours","window_mins":300,"used_percent":37.6,"resets_at":394200.0},
        {"name":"week","window_mins":null,"used_percent":20,"resets_at":null},
        {"name":"other","used_percent":104}]}},{"name":"quiet","plan":null}]}
        """
    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 3600)!
        return calendar
    }

    private func rows(_ wire: String = Self.wire) throws -> [InstanceHeartbeat] {
        try SHAFTJSON.decoder().decode(HeartbeatResponse.self, from: Data(wire.utf8)).instances
    }

    @Test func decodesDatesCountsAndMissingFields() throws {
        let samples = try rows()
        #expect(samples.map(\.name) == ["example", "quiet"])
        let active = try #require(samples.first)
        #expect(active.lastCycle == SHAFTJSON.parseStamp("2026-12-11T13:13:27+00:00"))
        #expect(active.cycles24h == 52)
        #expect(active.intervalS == 1098)
        #expect(active.window(24)?.inputTokens == 91_000_000)
        #expect(active.window(24)?.cachedTokens == 81_900_000)
        #expect(active.window(24)?.cachedPercent == 90)
        #expect(active.window(24)?.outputTokens == 276_000)
        #expect(active.window(24)?.sources.isEmpty == true)
        #expect(active.dailySourceLine == nil)
        #expect(active.hourly.first?.hour == "2026-12-11T14")
        #expect(active.hourly.first?.inputTokens == 12_500_000)
        #expect(active.hourly.first?.outputTokens == 6200)
        let quiet = try #require(samples.last)
        #expect(quiet.lastCycle == nil && quiet.intervalS == nil && quiet.cycles24h == 0)
        #expect(quiet.windows.isEmpty && quiet.hourly.isEmpty)
        #expect(active.plan == nil && quiet.plan == nil)
        #expect(try rows("{}").isEmpty)
    }

    @Test func decodesWindowSourcesAndFormatsOnlyTheDailySplit() throws {
        let unattributed = #",{"source":"unattributed","input_tokens":8000000,"cached_tokens":6000000,"output_tokens":1000000}"#
        let wire = """
            {"instances":[{"name":"example","windows":[
                {"hours":1,"sources":[{"source":"autonomous","input_tokens":10,"cached_tokens":0,"output_tokens":5}]},
                {"hours":24,"sources":[
                    {"source":"conversation","input_tokens":10000000,"cached_tokens":8000000,"output_tokens":1000000},
                    {"source":"autonomous","input_tokens":112000000,"cached_tokens":90000000,"output_tokens":3000000}\(unattributed)
                ]},
                {"hours":168,"sources":[]}
            ]}]}
            """
        let sample = try #require(try rows(wire).first)
        #expect(sample.window(1)?.sources.first?.source == .autonomous)
        #expect(sample.window(24)?.sources.first?.cachedTokens == 8_000_000)
        #expect(sample.window(168)?.sources.isEmpty == true)
        #expect(sample.dailySourceLine == "24 h: 11M in conversations · 115M autonomous · 9M not attributed")
        let withoutUnattributed = wire.replacingOccurrences(of: unattributed, with: "")
        #expect(try rows(withoutUnattributed).first?.dailySourceLine == "24 h: 11M in conversations · 115M autonomous")
    }

    @Test func decodesPlanAndCalculatesRemainingPercent() throws {
        let samples = try rows(Self.planWire)
        let plan = try #require(samples.first?.plan)
        #expect(plan.provider == "Codex")
        #expect(plan.windows.map(\.name) == ["5 hours", "week", "other"])
        #expect(plan.windows.map(\.windowMins) == [300, nil, nil])
        #expect(plan.windows.map(\.resetsAt) == [394200, nil, nil])
        #expect(plan.windows.map(\.leftPercent) == [62, 80, 0])
        #expect(samples.last?.plan == nil)
    }

    @Test func planWindowResetTextAndExpiry() throws {
        let windows = try #require(try rows(Self.planWire).first?.plan?.windows)
        let window = try #require(windows.first)
        let reset = Date(timeIntervalSince1970: 394200)
        let before = reset.addingTimeInterval(-130 * 60)
        #expect(!window.expired(now: before))
        #expect(window.resetText(now: before, calendar: calendar) == "Resets in 2 h 10 min · Mon 14:30")
        #expect(window.expired(now: reset))
        #expect(window.expired(now: reset.addingTimeInterval(1)))
        #expect(window.resetText(now: reset, calendar: calendar) == "Reset Mon 14:30, no report since")
        #expect(!windows[1].expired(now: reset))
        #expect(windows[1].resetText(now: reset, calendar: calendar) == nil)
    }

    @Test func accessibilityLabelDistinguishesLiveAndExpiredPlanWindows() throws {
        let sample = try #require(try rows(Self.planWire).first)
        let reset = Date(timeIntervalSince1970: 394200)
        #expect(sample.accessibilityLabel(now: reset.addingTimeInterval(-1), running: false, calendar: calendar)
                == "example, idle, Codex plan: 62% left of 5 hours, 80% left of week, 0% left of other")
        #expect(sample.accessibilityLabel(now: reset, running: false, calendar: calendar)
                == "example, idle, Codex plan: 5 hours: 38% used at last report, 80% left of week, 0% left of other")
    }

    @Test func demoHeartbeatIncludesPlanAndNull() throws {
        let now = Date(timeIntervalSince1970: 394200)
        let demo = DemoData.heartbeat(names: ["tundra", "wisp"], started: now, now: now)
        let data = try JSONSerialization.data(withJSONObject: demo)
        let samples = try SHAFTJSON.decoder().decode(HeartbeatResponse.self, from: data).instances
        let plan = try #require(samples.first?.plan)
        #expect(plan.windows.map(\.leftPercent) == [62, 39])
        #expect(plan.windows.map(\.resetsAt) == [now.timeIntervalSince1970 + 7200, now.timeIntervalSince1970 + 259200])
        #expect(samples.last?.plan == nil)
    }

    @Test func olderServerAnswersWithAnEmptyHeartbeat() async throws {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"not_found","message":"Nothing here."}}"#) }
        guard case .value(let answer, let etag) = try await server.client.heartbeat() else {
            Issue.record("Expected an empty response for 404")
            return
        }
        #expect(answer.instances.isEmpty && etag == nil)
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/heartbeat")
        #expect(request.header("Authorization") != nil)
    }

    @Test func heartbeatUsesConditionalRequests() async throws {
        let server = StubServer { request in
            request.header("If-None-Match") == "\"heartbeat\""
                ? .notModified : .json(200, Self.wire, headers: ["ETag": "\"heartbeat\""])
        }
        guard case .value(let answer, let etag) = try await server.client.heartbeat() else {
            Issue.record("Expected a heartbeat value")
            return
        }
        #expect(answer.instances.count == 2 && etag == "\"heartbeat\"")
        guard case .notModified = try await server.client.heartbeat(etag: etag) else {
            Issue.record("Expected 304 for a matching ETag")
            return
        }
    }

    @Test func tokenText() {
        #expect([0, 999, 6300, 999_950, 91_000_000, 2_000_000, 2_600_000, 1_500_000_000]
            .map(InstanceHeartbeat.tokenText) == ["0", "999", "6.3k", "1M", "91M", "2M", "2.6M", "1.5B"])
    }

    @Test func cadenceText() throws {
        let samples = try rows()
        #expect(samples.first?.cadenceText == "~18 min")
        #expect(samples.last?.cadenceText == "idle")
        let long = try rows(#"{"instances":[{"name":"example","interval_s":5400}]}"#)
        #expect(long.first?.cadenceText == "~2 h")
    }

    @Test func ringFraction() throws {
        let samples = try rows()
        let active = try #require(samples.first)
        let quiet = try #require(samples.last)
        let last = try #require(active.lastCycle)
        #expect(quiet.ringFraction(now: last, running: false) == 0)
        #expect(quiet.ringFraction(now: last, running: true) == 1)
        #expect(active.ringFraction(now: last.addingTimeInterval(-30), running: false) == 0)
        #expect(active.ringFraction(now: last.addingTimeInterval(549), running: false) == 0.5)
        #expect(active.ringFraction(now: last.addingTimeInterval(2000), running: false) == 1)
    }

    @Test func detailLineUsesLocalTimeAndOmitsMissingParts() throws {
        let samples = try rows()
        let active = try #require(samples.first)
        let last = try #require(active.lastCycle)
        #expect(active.detailLine(now: last, calendar: calendar) == "52 cycles in 24 h · every ~18 min · last 14:13")
        #expect(active.detailLine(now: last.addingTimeInterval(86400), calendar: calendar)
                == "52 cycles in 24 h · every ~18 min · last Fri 11 Dec 14:13")
        #expect(samples.last?.detailLine(now: last, calendar: calendar) == "")
        let one = try rows(#"{"instances":[{"name":"example","cycles_24h":1}]}"#)
        #expect(one.first?.detailLine(now: last, calendar: calendar) == "1 cycle in 24 h")
    }

    @Test func accessibilityLabelCombinesTheRowIntoSpokenText() throws {
        let samples = try rows()
        let active = try #require(samples.first)
        let last = try #require(active.lastCycle)
        #expect(active.accessibilityLabel(now: last, running: false, calendar: calendar)
                == "example, a cycle every ~18 minutes, last at 14:13, 91M tokens read and 276k written in 24 hours")
        #expect(samples.last?.accessibilityLabel(now: last, running: false, calendar: calendar) == "quiet, idle")
        #expect(samples.last?.accessibilityLabel(now: last, running: true, calendar: calendar) == "quiet, in a cycle")
    }
}

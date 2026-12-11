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
        #expect(active.hourly.first?.hour == "2026-12-11T14")
        #expect(active.hourly.first?.inputTokens == 12_500_000)
        #expect(active.hourly.first?.outputTokens == 6200)
        let quiet = try #require(samples.last)
        #expect(quiet.lastCycle == nil && quiet.intervalS == nil && quiet.cycles24h == 0)
        #expect(quiet.windows.isEmpty && quiet.hourly.isEmpty)
        #expect(try rows("{}").isEmpty)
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
